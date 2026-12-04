#!/usr/bin/env python3
import argparse
import hashlib
import json
import logging
import os
import re
from datetime import datetime, timezone
from pathlib import Path

import requests
from dotenv import load_dotenv
from translator import translate_english_to_japanese
from time_converter import convert_pacific_times_to_jst, convert_title_dates_to_jst
from playwright.sync_api import TimeoutError as PlaywrightTimeoutError
from playwright.sync_api import sync_playwright

load_dotenv()

PAGE = "https://www.withhive.com/notice/game/32"
GAME_ID = 32
STATE = Path(os.getenv("STATE_PATH", "state.json"))
WEBHOOK_MAINTENANCE = os.getenv("DISCORD_WEBHOOK_URL_MAINTENANCE", "").strip()
WEBHOOK_OTHER = os.getenv("DISCORD_WEBHOOK_URL_OTHER", "").strip()
USER_AGENT = (
    "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)
logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
log = logging.getLogger("notifier")


def clean(value):
    return re.sub(r"\s+", " ", value or "").strip()


def clean_body(value):
    """Normalize whitespace while retaining paragraph and line breaks."""
    lines = [
        re.sub(r"[ \t]+", " ", line).strip()
        for line in (value or "").replace("\r", "").split("\n")
    ]
    output = []
    for line in lines:
        if line:
            output.append(line)
        elif output and output[-1] != "":
            output.append("")
    return re.sub(r"\n+", "\n", "\n".join(output)).strip()


def open_browser():
    playwright = sync_playwright().start()
    browser = playwright.chromium.launch(headless=True)
    context = browser.new_context(
        user_agent=USER_AGENT,
        locale="ja-JP",
        viewport={"width": 1440, "height": 1100},
    )
    page = context.new_page()
    page.set_default_timeout(15000)
    return playwright, browser, context, page


def listing_rows(page):
    page.goto(PAGE, wait_until="domcontentloaded", timeout=60000)
    page.wait_for_timeout(2500)
    rows = page.locator("a").evaluate_all("""anchors => {
      const dateRe = /20\\d{2}[-./年]\\s*\\d{1,2}[-./月]\\s*\\d{1,2}/;
      const result = [];
      anchors.forEach((a, index) => {
        const title = (a.innerText || a.textContent || "").replace(/\\s+/g, " ").trim();
        if (!title || title.length > 300) return;
        let node = a;
        let rowText = "";
        for (let depth = 0; node && depth < 10; depth++, node = node.parentElement) {
          const text = (node.innerText || "").replace(/\\s+/g, " ").trim();
          if (dateRe.test(text)) {
            rowText = text;
            break;
          }
        }
        const match = rowText.match(dateRe);
        if (!match) return;
        const titleAt = rowText.indexOf(title);
        const category = titleAt >= 0 ? rowText.slice(0, titleAt).trim() : "";
        result.push({title, dateText: match[0], category, index});
      });
      return result;
    }""")
    # De-duplicate repeated title links, retaining the first visible row.
    unique = {}
    for row in rows:
        title = clean(row["title"])
        date_match = re.search(
            r"(20\d{2})[-./年]\s*(\d{1,2})[-./月]\s*(\d{1,2})",
            row["dateText"],
        )
        if not date_match:
            continue
        date = f"{int(date_match[1]):04d}-{int(date_match[2]):02d}-{int(date_match[3]):02d}"
        unique.setdefault((title, date), {
            "title": title,
            "date": date,
            "anchor_index": row["index"],
            "category": clean(row.get("category", "")),
        })
    return list(unique.values())


def resolve_detail_url(page, row):
    # The list uses javascript:void(0) links. Clicking is the authoritative
    # way to trigger WithHive's own route handler and reveal its notice ID.
    page.goto(PAGE, wait_until="domcontentloaded", timeout=60000)
    page.wait_for_timeout(1200)
    anchors = page.locator("a")
    matches = anchors.evaluate_all("""(els, wanted) => {
      const normalize = s => (s || "").replace(/\\s+/g, " ").trim();
      return els.map((a, index) => ({
        index,
        title: normalize(a.innerText || a.textContent)
      })).filter(x => x.title === wanted);
    }""", row["title"])
    if not matches:
        raise RuntimeError("Could not find notice link in rendered list: " + row["title"])
    try:
        anchors.nth(matches[0]["index"]).click()
        page.wait_for_url(re.compile(r"/notice/32/\d+/?$"), timeout=12000)
    except PlaywrightTimeoutError as exc:
        raise RuntimeError(
            "Click did not navigate to /notice/32/{noticeId} for: " + row["title"]
        ) from exc
    url = page.url.rstrip("/")
    if not re.search(r"/notice/32/\d+$", url):
        raise RuntimeError("Unexpected detail URL after click: " + url)
    return url


def collect_notices(page):
    rows = listing_rows(page)
    if not rows:
        raise RuntimeError(
            "No dated notice rows found in the rendered page. "
            "The site may have shown a security check or changed its layout."
        )
    items = []
    failures = []
    for row in rows:
        try:
            url = resolve_detail_url(page, row)
            items.append({
                "title": row["title"],
                "date": row["date"],
                "url": url,
                "category": row["category"],
            })
            log.info("Resolved notice: %s -> %s", row["title"], url)
        except Exception as exc:
            failures.append(f'{row["title"]}: {exc}')
            log.warning("Could not resolve notice URL: %s", failures[-1])
    if not items:
        raise RuntimeError("Could not resolve any notice detail URLs. " + "; ".join(failures[:3]))
    if failures:
        log.warning("Resolved %d notices; %d links failed.", len(items), len(failures))
    return items


def get_body(page, url):
    page.goto(url, wait_until="domcontentloaded", timeout=60000)
    page.wait_for_timeout(1000)
    selectors = [
        ".view-content", ".board-view-content", ".notice-content",
        ".detail-content", ".notice_view", ".view_wrap", ".contents",
        "article", "main",
    ]
    candidates = []
    for selector in selectors:
        locator = page.locator(selector)
        for index in range(min(locator.count(), 8)):
            text = clean_body(locator.nth(index).inner_text())
            if len(text) > 40:
                candidates.append(text)
    if candidates:
        body = max(candidates, key=len)
    else:
        body = page.locator("body").inner_text()
        for marker in ("개인정보", "Copyright ©"):
            if marker in body:
                body = body.split(marker, 1)[0]
        body = clean_body(body)
    # Avoid returning a generic security/interstitial page as notice content.
    if len(body) < 40 or "Please select the checkbox" in body:
        raise RuntimeError("Detail page did not contain readable notice text: " + url)
    return body[:12000]


def is_maintenance_notice(item):
    """Select notices whose WithHive list header/category is exactly メンテナンス."""
    return clean(item.get("category", "")) == "メンテナンス"


def row_key(row):
    identity = "\\0".join((
        clean(row.get("date", "")),
        clean(row.get("title", "")),
        clean(row.get("category", "")),
    ))
    return hashlib.sha256(identity.encode("utf-8")).hexdigest()


def item_key(item):
    return hashlib.sha256(item["url"].encode("utf-8")).hexdigest()


def load_state():
    try:
        return json.loads(STATE.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {"initialized": False, "notices": []}


def save_state(rows, row_keys, url_keys):
    STATE.write_text(json.dumps({
        "initialized": True,
        "updated_at": datetime.now(timezone.utc).isoformat(),
        "row_keys": sorted(set(row_keys)),
        # Retained for one-time migration from the previous URL-hash state format.
        "notices": sorted(set(url_keys)),
    }, ensure_ascii=False, indent=2), encoding="utf-8")


def post(content, webhook_url):
    if not webhook_url:
        raise RuntimeError("Discord webhook URL is not configured")
    # Discord limits message content to 2000 characters. Send long bilingual
    # notices as consecutive messages instead of silently truncating Japanese.
    remaining = content.strip()
    while remaining:
        if len(remaining) <= 1900:
            chunk, remaining = remaining, ""
        else:
            split_at = remaining.rfind("\n", 0, 1900)
            if split_at < 900:
                split_at = 1900
            chunk, remaining = remaining[:split_at].strip(), remaining[split_at:].strip()
        response = requests.post(webhook_url, json={"content": chunk}, timeout=30)
        response.raise_for_status()


def test_latest():
    playwright, browser, context, page = open_browser()
    try:
        items = collect_notices(page)
        items.sort(key=lambda item: (item["date"], item["url"]), reverse=True)
        maintenance_items = [item for item in items if is_maintenance_notice(item)]
        other_items = [item for item in items if not is_maintenance_notice(item)]
        selected = []
        if maintenance_items:
            selected.append((maintenance_items[0], WEBHOOK_MAINTENANCE, "maintenance"))
        if other_items:
            selected.append((other_items[0], WEBHOOK_OTHER, "other"))
        if not selected:
            raise RuntimeError("No notices found in the latest notice list.")

        reports = []
        for item, webhook_url, channel in selected:
            body = get_body(page, item["url"])
            translated = translate_english_to_japanese(convert_pacific_times_to_jst(body, item["date"]))
            report = (
                f"## {channel.title()} channel test\n\n"
                f"- Date: **{item['date']}**\n"
                f"- Title: **{convert_title_dates_to_jst(item['title'], body, item['date'])}**\n"
                f"- URL: {item['url']}\n"
                f"- Category: **{item['category']}**\n\n"
                f"### English\n\n{body}\n\n"
                f"### 日本語訳\n\n{translated}\n"
            )
            reports.append(report)
            if os.getenv("TEST_POST_TO_DISCORD", "").lower() == "true":
                post(
                    f"🧪 **取得テスト投稿（{item['category']}）**\n"
                    f"**{convert_title_dates_to_jst(item['title'], body, item['date'])}**\n掲載日: {item['date']}\n{item['url']}\n\n"
                    f"**English**\n{body}\n\n**日本語訳（Argos Translate）**\n{translated}",
                    webhook_url,
                )
                log.info("Posted latest %s notice test to Discord.", channel)

        report = (
            "# WithHive latest notice — scraper + translation test\n\n"
            f"- Parsed notices: **{len(items)}**\n"
            f"- Maintenance sample: **{'found' if maintenance_items else 'not found'}**\n"
            f"- Other-category sample: **{'found' if other_items else 'not found'}**\n\n"
            + "\n".join(reports)
        )
        if os.getenv("TEST_POST_TO_DISCORD", "").lower() == "true":
            report += "\n- Discord: **posted to each available category channel**\n"
        else:
            report += "\n- Discord: **dry run; not posted**\n"
        print(report)
        summary_path = os.getenv("GITHUB_STEP_SUMMARY")
        if summary_path:
            with open(summary_path, "a", encoding="utf-8") as summary:
                summary.write(report)
        log.info("Latest notice scraper test passed; parsed %d notice(s).", len(items))
    finally:
        context.close()
        browser.close()
        playwright.stop()


def simulate_new():
    """Exercise both category webhook routes without touching production state."""
    playwright, browser, context, page = open_browser()
    try:
        rows = listing_rows(page)
        maintenance_rows = [
            row for row in rows
            if clean(row.get("category", "")) == "メンテナンス"
        ]
        other_rows = [
            row for row in rows
            if clean(row.get("category", "")) != "メンテナンス"
        ]
        if not maintenance_rows:
            raise RuntimeError("No maintenance notices found for new-notice simulation.")

        maintenance_row = max(maintenance_rows, key=lambda value: value["date"])
        # Use a real non-maintenance notice when available. If the live list has
        # none, reuse the maintenance article as clearly labelled routing-test data.
        other_row = (
            max(other_rows, key=lambda value: value["date"])
            if other_rows else {
                **maintenance_row,
                "category": "その他（Webhookルートテスト）",
            }
        )

        samples = [
            (maintenance_row, WEBHOOK_MAINTENANCE, "maintenance"),
            (other_row, WEBHOOK_OTHER, "other"),
        ]
        reports = [
            "# WithHive two-channel notification simulation\n\n",
            "- Production state: **not read or modified**\n",
        ]
        for row, webhook_url, channel in samples:
            url = resolve_detail_url(page, row)
            body = get_body(page, url)
            translated = translate_english_to_japanese(convert_pacific_times_to_jst(body, row["date"]))
            simulated_category = row["category"]
            message = (
                f'🧪 **通知シミュレーション（{simulated_category}）**\n'
                f'**{row["title"]}**\n掲載日: {row["date"]}\n{url}\n'
                f'カテゴリ: {simulated_category}\n\n'
                f'**English**\n{body}\n\n'
                f'**日本語訳（Argos Translate）**\n{translated}'
            )
            reports.append(
                f"## {channel.title()} channel\n\n"
                f"- Category: **{simulated_category}**\n"
                f"- Date: **{row['date']}**\n"
                f"- Title: **{convert_title_dates_to_jst(row['title'], body, row['date'])}**\n"
                f"- URL: {url}\n\n"
                f"### English\n\n{body}\n\n"
                f"### 日本語訳\n\n{translated}\n"
            )
            if os.getenv("SIMULATION_POST_TO_DISCORD", "").lower() == "true":
                post(message, webhook_url)
                log.info("Simulation notice posted to %s channel.", channel)
                reports.append("- Discord: **posted**\n")
            else:
                log.info("Discord posting skipped for %s channel (dry run).", channel)
                reports.append("- Discord: **dry run; not posted**\n")

        report = "\n".join(reports)
        print(report)
        summary_path = os.getenv("GITHUB_STEP_SUMMARY")
        if summary_path:
            with open(summary_path, "a", encoding="utf-8") as summary:
                summary.write(report)
    finally:
        context.close()
        browser.close()
        playwright.stop()

def main():
    if not WEBHOOK_MAINTENANCE or not WEBHOOK_OTHER:
        raise RuntimeError(
            "Both DISCORD_WEBHOOK_URL_MAINTENANCE and DISCORD_WEBHOOK_URL_OTHER must be configured"
        )
    playwright, browser, context, page = open_browser()
    try:
        rows = listing_rows(page)
        state = load_state()
        if not state.get("initialized"):
            log.info(
                "Baseline initialized with %d existing notices; no historical notifications sent.",
                len(rows),
            )
            save_state(rows, [row_key(row) for row in rows], [])
            return

        previous_row_keys = set(state.get("row_keys", []))
        previous_url_keys = set(state.get("notices", []))
        processed_row_keys = set(previous_row_keys)

        if "row_keys" not in state:
            # One-time compatibility migration from the old URL-hash state format.
            log.info("Migrating legacy state; resolving the current notice list once.")
            items = collect_notices(page)
            current_url_keys = {item_key(item) for item in items}
            processed_row_keys.update(row_key(row) for row in rows)
            new_items = [
                item for item in items
                if item_key(item) not in previous_url_keys
            ]
            previous_url_keys.update(current_url_keys)
        else:
            # The list exposes category/title/date. Open details only for new rows,
            # regardless of category; existing notices remain untouched.
            candidates = [row for row in rows if row_key(row) not in previous_row_keys]
            new_items = []
            for row in candidates:
                try:
                    url = resolve_detail_url(page, row)
                    item = {
                        "title": row["title"],
                        "date": row["date"],
                        "url": url,
                        "category": row["category"],
                    }
                    new_items.append(item)
                    processed_row_keys.add(row_key(row))
                    previous_url_keys.add(item_key(item))
                except Exception:
                    log.exception("Could not resolve new notice: %s", row["title"])

        new_items.sort(key=lambda item: (item["date"], item["url"]))
        log.info("New notices selected across all categories: %d.", len(new_items))
        for item in new_items:
            try:
                body = get_body(page, item["url"])
            except Exception as exc:
                log.exception("Could not fetch notice body: %s", item["url"])
                body = "(本文を取得できませんでした: " + str(exc)[:300] + ")"
            translated = translate_english_to_japanese(convert_pacific_times_to_jst(body, item["date"]))
            webhook_url = (
                WEBHOOK_MAINTENANCE
                if is_maintenance_notice(item)
                else WEBHOOK_OTHER
            )
            post(
                f'**{convert_title_dates_to_jst(item["title"], body, item["date"])}**\n掲載日: {item["date"]}\n{item["url"]}\n'
                f'カテゴリ: {item.get("category", "その他")}\n\n'
                f'**English**\n{body}\n\n**日本語訳（Argos Translate）**\n{translated}',
                webhook_url,
            )
            log.info(
                "Posted to %s channel: %s",
                "maintenance" if is_maintenance_notice(item) else "other",
                item["title"],
            )

        # A failed URL resolution is deliberately left unseen so the next poll retries it.
        save_state(rows, processed_row_keys, previous_url_keys)
        log.info("Checked %d list rows; sent %d new notice(s).", len(rows), len(new_items))
    finally:
        context.close()
        browser.close()
        playwright.stop()


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "--simulate-new",
        action="store_true",
        help="Run the new-notice pipeline without touching production state.",
    )
    parser.add_argument(
        "--test-latest",
        action="store_true",
        help="Print the latest live notice and add it to the GitHub Actions job summary.",
    )
    args = parser.parse_args()
    try:
        if args.simulate_new:
            simulate_new()
        elif args.test_latest:
            test_latest()
        else:
            main()
    except Exception as exc:
        log.exception("Monitor/test failed")
        if not (args.test_latest or args.simulate_new):
            for webhook_url in (WEBHOOK_MAINTENANCE, WEBHOOK_OTHER):
                if not webhook_url:
                    continue
                try:
                    post(
                        "⚠️ WithHive通知監視でエラーが発生しました。\n"
                        f"`{type(exc).__name__}: {str(exc)[:1000]}`",
                        webhook_url,
                    )
                except Exception:
                    log.exception("Discord error notification failed")
        raise
