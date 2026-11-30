# Luxembourg nurse job watcher

Checks Luxembourg hospital and job-board pages once a day and **emails new nursing jobs** to you and your wife.
Jobs that look like consultation, coordination, oncology, diabetes, day-hospital, quality or similar roles get a ⭐.
Every Monday with nothing new, you get a short "still running" email so you know it hasn't stopped.

**Sites checked:** CHL, CHdN (Ettelbruck/Wiltz), Hôpitaux Robert Schuman, Moovijob (all employers),
plus best effort: CHEM and Stëftung Hëllef Doheem (via alleyesonme.jobs), MediNation and STM. Those four
sites sometimes block automatic checks. Moovijob already lists many of the same jobs, so little is lost.

## 1. Get a Gmail app password (3 minutes)
GitHub needs to log in to a Gmail account to send the email. Google doesn't allow your normal password
for this, so you create an **app password**: a 16-character code that can only be used to send mail
and can be revoked at any time.

1. Go to <https://myaccount.google.com/security> and turn on **2-Step Verification** (required).
2. Go to <https://myaccount.google.com/apppasswords>, type a name (e.g. "Job watcher") and click **Create**.
3. Copy the 16-character code (spaces don't matter).

Tip: you can make a separate free Gmail account just for sending, if you prefer not to use your main one.

## 2. Add the secrets to GitHub
In this repository go to **Settings → Secrets and variables → Actions → New repository secret** and add:

| Name | Value |
|---|---|
| `SMTP_USER` | the Gmail address that sends (the one you made the app password for) |
| `SMTP_PASSWORD` | the 16-character app password |
| `EMAIL_TO` | who receives it, comma-separated: `you@example.com, wife@example.com` |

## 3. Test it
Go to **Actions → Check Luxembourg nurse jobs → Run workflow**.
The first run emails everything open right now. After that, you only get new jobs, once a day at about 07:17.

If the email doesn't arrive, check the spam folder first, then open the run in the **Actions** tab
and look at the "Run scraper" step. If sending fails, the run shows red, GitHub emails you about it,
and the jobs are sent again on the next run.

## Run it on a computer instead
```bash
pip install -r requirements.txt
python -m playwright install chromium
python scraper.py --dry-run     # see what it finds, sends nothing
```

## Changing what it looks for
All the settings are at the top of `scraper.py`:
- `SOURCES`: the sites. Add a page by copying a block.
- `EXCLUDE_WORDS`: jobs to skip (paediatrics, psychiatry, ER, nursing homes, internships …).
- `PRIORITY_WORDS`: words that earn a ⭐.
- `ONLY_PRIORITY: "true"` (in `.github/workflows/check-jobs.yml`): get alerts for starred jobs only.
- `WEEKLY_HEARTBEAT: "false"` (same file): turn off the Monday "still running" email.

## If a site stops working
Websites change their layout. If the email says "Could not check: X", or a site always shows 0 jobs:
run `python scraper.py --dry-run`, then ask Claude Code: *"the X source in scraper.py finds 0 jobs, fix it"*.
