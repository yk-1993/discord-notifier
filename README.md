# WithHive → Discord notifier

Monitors [The World Of Magic notice page](https://www.withhive.com/notice/game/32) and posts new notices to Discord.

## Behavior

- Checks approximately every 10 minutes with GitHub Actions.
- Uses a headless Chromium browser to click WithHive's JavaScript-driven notice links and resolve their real detail URLs.
- Posts only newly detected notices whose WithHive list category/header is exactly **メンテナンス**; title keywords are not used for classification.
- Includes the notice title, URL, registration date, English body, and Japanese translation in Discord.
- The first run records existing notices as a baseline without sending historical posts.
- Persists state as a GitHub Actions artifact, not a repository commit.
- Sends a Discord alert on monitor errors.
- Runs a daily health check and alerts if the latest successful state artifact is older than 24 hours.

GitHub scheduled workflows are best-effort and may be delayed.

## Scraper test

The **WithHive latest notice scraper test** workflow can be run manually from the Actions tab. It renders the live list in Chromium, clicks each dated notice link to obtain its actual `/notice/32/{noticeId}` route, then extracts each row's category/header and tests the newest notice categorized as **メンテナンス**. The title, category, date, URL, parsed count, and body appear in the run log and job summary. The test does not post to Discord or modify monitoring state.

## Setup

1. Open **Settings → Secrets and variables → Actions** in this repository.
2. Add a repository secret named `DISCORD_WEBHOOK_URL`, with your Discord incoming webhook URL as its value.
3. Enable GitHub Actions if prompted.
4. Run **WithHive notice monitor** manually once to initialize the baseline.
5. Check the run log and confirm the `withhive-state` artifact was uploaded.

Never put a real webhook URL, token, or other secret in source code, workflow files, or commits. GitHub's automatically provided `GITHUB_TOKEN` is used for artifact access.

## Local run

Python 3.11+:

```bash
python -m venv .venv
source .venv/bin/activate  # Windows: .venv\\Scripts\\activate
pip install -r requirements.txt
python -m playwright install chromium
cp .env.example .env
# Put DISCORD_WEBHOOK_URL in .env, or export it in your shell.
python notifier.py
```

The first run creates `state.json`; it is gitignored.

To test scraping without sending Discord messages or changing state:

```bash
python notifier.py --test-latest
```

The scraper deliberately fails rather than overwriting state if it cannot resolve notice links. Verify the latest-notice output against the live page.


## English-to-Japanese translation

Notices are translated locally with Argos Translate and posted with the English
original followed by the Japanese translation. The English-to-Japanese model is
downloaded automatically on the first run and cached by GitHub Actions.

The scraper test workflow includes a `post_to_discord` manual input (default:
false). A one-time push-triggered Discord test is also supported by a commit
message containing `[discord-test]`.
