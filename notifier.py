#!/usr/bin/env python3
import argparse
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


def extract_date_context(anchor):
    node = anchor
    for _ in range(9):
        if node is None:
            break
        context = clean(node)
        if re.search(r"20\d{2}[.年/-]\s*\d{1,2}[.月/-]\s*\d{1,2}", context):
            return context
        node = node.parent
    return clean(anchor)


def parse_list(soup):
    found = {}
    # Title and date can be in sibling elements, so inspect ancestors of every link.
    for anchor in soup.select("a[href]"):
        title = clean(anchor)
        href = anchor.get("href", "").strip()
        if not title or len(title) > 300 or not href or href.startswith(("javascript:", "#")):
            continue
        url = urljoin(PAGE, href)
        if urlparse(url).netloc not in ("www.withhive.com", "withhive.com"):
            continue
        context = extract_date_context(anchor)
        if not re.search(r"20\d{2}[.年/-]\s*\d{1,2}[.月/-]\s*\d{1,2}", context):
            continue
        item = {"title": title, "url": url, "date": date_from(context)}
        if url not in found or len(title) > len(found[url]["title"]):
            found[url] = item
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


def test_latest():
    items = parse_list(fetch(PAGE))
    if not items:
        raise RuntimeError("Test failed: no notices parsed from the live page.")
    item = max(items, key=lambda entry: (entry["date"], entry["url"]))
    body = get_body(item["url"])
    report = (
        "# WithHive latest notice — scraper test\n\n"
        f"- Parsed notices: **{len(items)}**\n"
        f"- Date: **{item['date']}**\n"
        f"- Title: **{item['title']}**\n"
        f"- URL: {item['url']}\n\n"
        "## Body\n\n"
        f"{body or '(本文を取得できませんでした)'}\n"
    )
    print(report)
    summary_path = os.getenv("GITHUB_STEP_SUMMARY")
    if summary_path:
        with open(summary_path, "a", encoding="utf-8") as summary:
            summary.write(report)
    log.info("Latest notice test passed; parsed %d notice(s).", len(items))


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
    parser = argparse.ArgumentParser()
    parser.add_argument("--test-latest", action="store_true",
                        help="Print the latest live notice and add it to the GitHub Actions job summary.")
    args = parser.parse_args()
    try:
        if args.test_latest:
            test_latest()
        else:
            main()
    except Exception as exc:
        log.exception("Monitor/test failed")
        if WEBHOOK and not args.test_latest:
            try:
                post(f"⚠️ WithHive通知監視でエラーが発生しました。\n`{type(exc).__name__}: {str(exc)[:1000]}`")
            except Exception:
                log.exception("Discord error notification failed")
        raise
