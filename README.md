# Luxembourg nurse job watcher

Checks Luxembourg hospital and job-board pages once a day. Sends **new** nursing jobs to Telegram.
Jobs that look like consultation, coordination, oncology, diabetes, day-hospital or similar roles get a ⭐.

**Sites checked:** CHL, CHdN (Ettelbruck/Wiltz), CHEM, Hôpitaux Robert Schuman, Stëftung Hëllef Doheem, Moovijob, MediNation, STM.

## 1. Make a Telegram bot (5 minutes)
1. In Telegram, open **@BotFather**, send `/newbot`, and follow the steps. Copy the **token** it gives you.
2. Send any message (for example "hi") to your new bot.
3. Open `https://api.telegram.org/bot<TOKEN>/getUpdates` in a browser. Find `"chat":{"id": ...}`. That number is your **chat ID**.
   - Want your wife to get the alerts too? Make a Telegram group with both of you and the bot, send a message in the group, and use the group's chat ID (it starts with `-`).

## 2. Option A: run it free on GitHub, every day
1. Create a new **private** repository on GitHub and upload all these files, including the `.github` folder.
2. Go to **Settings → Secrets and variables → Actions → New repository secret** and add:
   - `TELEGRAM_BOT_TOKEN`
   - `TELEGRAM_CHAT_ID`
3. Go to **Actions → Check Luxembourg nurse jobs → Run workflow** to test it.
   The first run sends everything that's open now. After that, you only get new jobs.

## 3. Option B: run it on your computer or in Claude Code
```bash
pip install -r requirements.txt
python -m playwright install chromium
python scraper.py --dry-run     # see what it finds, sends nothing
export TELEGRAM_BOT_TOKEN=...   # on Windows: set TELEGRAM_BOT_TOKEN=...
export TELEGRAM_CHAT_ID=...
python scraper.py
```

## Changing what it looks for
All the settings are at the top of `scraper.py`:
- `SOURCES`: the sites. Add a page by copying a block.
- `EXCLUDE_WORDS`: jobs to skip (paediatrics, psychiatry, ER, nursing homes …).
- `PRIORITY_WORDS`: words that earn a ⭐.
- `ONLY_PRIORITY=true` (in the workflow file): get alerts for starred jobs only.

## If a site stops working
Websites change their layout. If the daily message says "Could not check: X", or a site always shows 0 jobs:
run `python scraper.py --dry-run`, then ask Claude Code: *"the X source in scraper.py finds 0 jobs, fix it"*.
