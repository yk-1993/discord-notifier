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
GAME_ID = 32
DETAIL_BASE = "https://www.withhive.com/notice"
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


def ancestor_nodes(node, limit=7):
    current = node
    for _ in range(limit):
        if current is None:
            break
        yield current
        current = current.parent


def notice_id_from(anchor):
    # WithHive renders list links as javascript:void(0); the detail ID is
    # carried by onclick/data attributes on the link or its surrounding row.
    values = []
    for node in ancestor_nodes(anchor):
        for key, value in getattr(node, "attrs", {}).items():
            if key == "href":
                continue
            if isinstance(value, list):
                value = " ".join(str(part) for part in value)
            values.append(f"{key}={value}")
    joined = " ".join(values)

    route = re.search(r"/notice/\d+/(\d+)", joined)
    if route:
        return route.group(1)

    keyed = re.search(
        r"(?:notice[_-]?(?:no|id|seq)|(?:no|id|seq|idx))\D{0,12}(\d{4,})",
        joined,
        re.IGNORECASE,
    )
    if keyed:
        return keyed.group(1)

    # Common onclick forms pass the notice number as a numeric argument.
    candidates = re.findall(r"(?<!\d)(\d{4,})(?!\d)", joined)
    return candidates[-1] if candidates else None


def parse_list(soup):
    found = {}
    for anchor in soup.select("a"):
        title = clean(anchor)
        if not title or len(title) > 300:
            continue

        context = ""
        for node in ancestor_nodes(anchor, 9):
            context = clean(node)
            if re.search(r"20\d{2}[.年/-]\s*\d{1,2}[.月/-]\s*\d{1,2}", context):
                break
        date_match = re.search(
            r"20\d{2}[.年/-]\s*\d{1,2}[.月/-]\s*\d{1,2}", context
        )
        if not date_match:
            continue

        href = (anchor.get("href") or "").strip()
        match = re.search(r"/notice/(\d+)/(\d+)", href)
        if match:
            game_id, notice_id = match.groups()
        else:
            notice_id = notice_id_from(anchor)
            game_id = str(GAME_ID)

        if not notice_id:
            log.debug("Skipping dated link without notice ID: %s", title)
            continue

        url = f"{DETAIL_BASE}/{game_id}/{notice_id}"
        found[url] = {
            "title": title,
            "url": url,
            "date": date_from(date_match.group(0)),
        }

    return list(found.values())


def get_body(url):
    soup = fetch(url)
    selectors = (
        ".view-content", ".board-view-content", ".notice-content",
        ".detail-content", ".notice_view", ".view_wrap", ".contents",
        "article", "main",
    )
    candidates = []
    for selector in selectors:
        for node in soup.select(selector):
            text = clean(node)
            if len(text) > 30:
                candidates.append(text)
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
        raise RuntimeError(
            "No notices parsed. Could not extract detail IDs from list links; "
            "inspect the page's onclick/data attributes."
        )
    items.sort(key=lambda entry: (entry["date"], entry["url"]), reverse=True)
    item = items[0]
    body = get_body(item["url"])
    if not body:
        raise RuntimeError(f"Detail page returned no readable body: {item['url']}")
    report = (
        "# WithHive latest notice — scraper test\n\n"
        f"- Parsed notices: **{len(items)}**\n"
        f"- Date: **{item['date']}**\n"
        f"- Title: **{item['title']}**\n"
        f"- URL: {item['url']}\n\n"
        "## Body\n\n"
        f"{body}\n"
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
        raise RuntimeError("No notices parsed; refusing to overwrite state.")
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
