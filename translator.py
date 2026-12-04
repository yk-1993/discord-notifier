import logging
import re

import argostranslate.package
import argostranslate.translate

log = logging.getLogger("notifier.translator")


def ensure_english_japanese_model():
    source = argostranslate.translate.get_language_from_code("en")
    target = argostranslate.translate.get_language_from_code("ja")
    if source and target and source.get_translation(target):
        return

    log.info("Installing Argos Translate English-to-Japanese model...")
    argostranslate.package.update_package_index()
    packages = argostranslate.package.get_available_packages()
    package = next((p for p in packages if p.from_code == "en" and p.to_code == "ja"), None)
    if package is None:
        raise RuntimeError("Argos Translate English-to-Japanese model is unavailable")
    argostranslate.package.install_from_path(package.download())

    source = argostranslate.translate.get_language_from_code("en")
    target = argostranslate.translate.get_language_from_code("ja")
    if not source or not target or not source.get_translation(target):
        raise RuntimeError("Argos Translate English-to-Japanese model installation failed")


def _translate_line(line):
    """Translate one source line, splitting only when it exceeds the model limit."""
    remaining = re.sub(r"[ \t]+", " ", line).strip()
    if not remaining:
        return ""

    chunks = []
    while remaining:
        if len(remaining) <= 2500:
            chunks.append(remaining)
            break
        split_at = remaining.rfind(" ", 0, 2500)
        if split_at < 1200:
            split_at = 2500
        chunks.append(remaining[:split_at].strip())
        remaining = remaining[split_at:].strip()

    return " ".join(
        argostranslate.translate.translate(chunk, "en", "ja")
        for chunk in chunks
    )


def translate_english_to_japanese(text):
    if not text or not text.strip():
        return ""
    ensure_english_japanese_model()

    # Translate line by line so paragraph and intentional line breaks survive.
    normalized = text.replace("\r\n", "\n").replace("\r", "\n")
    normalized = re.sub(r"\n+", "\n", normalized)
    translated_lines = [_translate_line(line) for line in normalized.split("\n")]
    translated = "\n".join(translated_lines)
    return re.sub(r"\n+", "\n", translated).strip()
