#!/usr/bin/env python3
import hashlib
import json
import logging
import os
import re
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urljoin, urlparse

import requests
from bs4 import BeautifulSoup
from dotenv import load_dotenv

load_dotenv()

PAGE = "https://www.withhive.com/notice/game/32"
STATE = Path(os.getenv("STATE_PATH", "state.json"))
WEBHOOK = os.getenv("DISCORD_WEBHOOK_URL", "").strip()
SESSION = requests.Session()
SESSION.headers.update({
    "User-Agent": "Mozilla/5.0 (compatible; WithHiveDiscordNotifier/1.0)",
    "Accept-Language": "ja,en;q=0.9,ko;q=0.8",
})
logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
log = logging.getLogger("notifier")


def clean(node):
    return re.sub(r"\s+", " ", node.get_text(" ", strip=True)).strip()


def fetch(url):
    response = SESSION.get(url, timeout=30)
    response.raise_for_status()
    response.encoding = response.apparent_encoding or response.encoding
    return BeautifulSoup(response.text, "html.parser")


def date_from(value):
    match = re.search(r"(20\d{2})[.年/-]\s*(\d{1,2})[.月/-]\s*(\d{1,2})", value)
    if match:
        return f"{int(match[1]):04d}-{int(match[2]):02d}-{int(match[3]):02d}"
    return value[:40]


def parse_list(soup):
    found = {}
    for row in soup.select("tr, li, .notice-item, .board-list-item, .list-item"):
        links = row.select("a[href]")
        if not links:
            continue
        anchor = max(links, key=lambda node: len(clean(node)))
        title, href, context = clean(anchor), anchor.get("href", "").strip(), clean(row)
        if not title or len(title) > 300 or not re.search(r"20\d{2}", context):
            continue
        if not href or href.startswith(("javascript:", "#")):
            continue
        url = urljoin(PAGE, href)
        if urlparse(url).netloc not in ("www.withhive.com", "withhive.com"):
            continue
        found[url] = {"title": title, "url": url, "date": date_from(context)}

    if not found:
        for anchor in soup.select("a[href]"):
            title, href = clean(anchor), anchor.get("href", "").strip()
            context = clean(anchor.parent) if anchor.parent else title
            if not title or len(title) > 300 or not re.search(r"20\d{2}", context):
                continue
            if not href or href.startswith(("javascript:", "#")):
                continue
            url = urljoin(PAGE, href)
            if urlparse(url).netloc in ("www.withhive.com", "withhive.com"):
                found[url] = {"title": title, "url": url, "date": date_from(context)}
    return list(found.values())


def get_body(url):
    soup = fetch(url)
    selectors = (".view-content", ".board-view-content", ".notice-content",
                 ".detail-content", ".contents", "article", "main")
    candidates = [clean(node) for selector in selectors for node in soup.select(selector)
                  if len(clean(node)) > 30]
    if candidates:
        return max(candidates, key=len)[:12000]
    for node in soup.select("script,style,nav,header,footer,aside"):
        node.decompose()
    candidates = [clean(node) for node in soup.select("div,section") if len(clean(node)) > 60]
    return (max(candidates, key=len) if candidates else clean(soup.body or soup))[:12000]


def item_key(item):
    return hashlib.sha256(item["url"].encode("utf-8")).hexdigest()


def load_state():
    try:
        return json.loads(STATE.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {"initialized": False, "notices": []}


def save_state(items):
    STATE.write_text(json.dumps({
        "initialized": True,
        "updated_at": datetime.now(timezone.utc).isoformat(),
        "notices": [item_key(item) for item in items],
    }, ensure_ascii=False, indent=2), encoding="utf-8")


def post(content):
    if not WEBHOOK:
        raise RuntimeError("DISCORD_WEBHOOK_URL is not configured")
    response = SESSION.post(WEBHOOK, json={"content": content[:1950]}, timeout=30)
    response.raise_for_status()


def main():
    if not WEBHOOK:
        raise RuntimeError("DISCORD_WEBHOOK_URL is not configured")
    items = parse_list(fetch(PAGE))
    if not items:
        raise RuntimeError("No notices parsed; refusing to overwrite state. Site markup may have changed.")
    items.sort(key=lambda item: (item["date"], item["url"]), reverse=True)
    state = load_state()
    if not state.get("initialized"):
        log.info("Baseline initialized with %d existing notices; no historical notifications sent.", len(items))
        save_state(items)
        return

    previous = set(state.get("notices", []))
    new_items = [item for item in items if item_key(item) not in previous]
    new_items.sort(key=lambda item: (item["date"], item["url"]))
    for item in new_items:
        try:
            body = get_body(item["url"])
        except requests.RequestException as exc:
            log.warning("Detail fetch failed for %s: %s", item["url"], exc)
            body = "(本文を取得できませんでした)"
        post(f'**{item["title"]}**\n掲載日: {item["date"]}\n{item["url"]}\n\n{body}')
        log.info("Posted: %s", item["title"])

    save_state(items)
    log.info("Checked %d notices; sent %d new notice(s).", len(items), len(new_items))


if __name__ == "__main__":
    try:
        main()
    except Exception as exc:
        log.exception("Monitor failed")
        if WEBHOOK:
            try:
                post(f"⚠️ WithHive通知監視でエラーが発生しました。\n`{type(exc).__name__}: {str(exc)[:1000]}`")
            except Exception:
                log.exception("Discord error notification failed")
        raise
