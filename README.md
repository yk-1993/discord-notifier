# WithHive → Discord notifier

Monitors [The World Of Magic notice page](https://www.withhive.com/notice/game/32) and posts new notices to Discord.

## Behavior

- Checks approximately every 10 minutes with GitHub Actions.
- Posts each newly detected notice's title, URL, registration date, and page text.
- The first run records existing notices as a baseline without sending historical posts.
- Persists state as a GitHub Actions artifact, not a repository commit.
- Sends a Discord alert on monitor errors.
- Runs a daily health check and alerts if the latest successful state artifact is older than 24 hours.

GitHub scheduled workflows are best-effort and may be delayed.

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
cp .env.example .env
# Set DISCORD_WEBHOOK_URL in your shell environment; do not commit .env.
export DISCORD_WEBHOOK_URL="https://discord.com/api/webhooks/..."
python notifier.py
```

The first run creates `state.json`; it is gitignored.

## Scraper note

The site markup may change. The scraper uses semantic table/list structures and conservative fallbacks, and deliberately fails rather than overwriting state if it cannot find notices. Verify the first run's logs against the live notice page.
