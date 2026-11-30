"""
Luxembourg nurse job watcher.

Checks hospital and job-board pages, keeps nursing jobs that fit the profile
(day-time, consultation / coordination / oncology / diabetes ...), remembers
what was already seen in seen.json, and EMAILS the new jobs.

Run:  python scraper.py            (normal run, emails new jobs)
      python scraper.py --dry-run  (print matches, send nothing, save nothing)

Email settings come from environment variables (GitHub secrets):
  SMTP_USER      the Gmail address that sends the alert
  SMTP_PASSWORD  that account's 16-character Google *app password*
  EMAIL_TO       who receives it, comma-separated (e.g. "me@x.com, wife@y.com")
  SMTP_HOST / SMTP_PORT  optional, default smtp.gmail.com / 465
"""

import argparse
import datetime as dt
import json
import os
import re
import smtplib
import sys
import time
import unicodedata
from email.message import EmailMessage
from pathlib import Path
from urllib.parse import urljoin, urldefrag

import requests
from bs4 import BeautifulSoup

HERE = Path(__file__).parent
SEEN_FILE = HERE / "seen.json"
LAST_RUN_FILE = HERE / "last_run.txt"

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/124.0 Safari/537.36"
    ),
    "Accept-Language": "fr-LU,fr;q=0.9,en;q=0.8",
}

# ---------------------------------------------------------------------------
# 1. WHERE TO LOOK
#    url_must_contain:     only links whose address contains this text are jobs.
#    url_must_not_contain: skip links containing any of these (menus, categories).
#    render: True = page builds its list with JavaScript, so open it in a
#            real (headless) browser via Playwright.
# ---------------------------------------------------------------------------
SOURCES = [
    {
        "name": "CHL (Luxembourg City)",
        "urls": [f"https://chl-career.talent-soft.com/job/list-of-jobs.aspx?page={p}" for p in range(1, 7)],
        "url_must_contain": "/offre-de-emploi/",
    },
    {
        # chdn.lu shows this skeeled board inside a frame; reading it directly is faster.
        "name": "CHdN (Ettelbruck / Wiltz)",
        "urls": ["https://app.skeeled.com/board/654234b5f5038f18f8c97b13"],
        "url_must_contain": "skeeled.com/offer",
    },
    {
        "name": "CHEM (Esch / Dudelange / Niederkorn)",
        "urls": ["https://alleyesonme.jobs/en/company/centre-hospitalier-emile-mayrisch-chem/jobs"],
        "url_must_contain": "/jobs/",
        "render": True,
    },
    {
        "name": "Hôpitaux Robert Schuman (Luxembourg City)",
        "urls": [f"https://recrutement.hs.lu/fr/annonces?page={p}" for p in range(1, 4)],
        "url_must_contain": "/annonce/",
        "render": True,
    },
    {
        "name": "Stëftung Hëllef Doheem",
        "urls": ["https://alleyesonme.jobs/company/steftung-hellef-doheem/jobs"],
        "url_must_contain": "/jobs/",
        "render": True,
    },
    {
        "name": "Moovijob (all employers)",
        "urls": [
            "https://en.moovijob.com/job-offers/jobs-luxembourg/profession-nurse",
            "https://en.moovijob.com/job-offers/jobs-luxembourg/profession-nurse/page-2",
            "https://en.moovijob.com/job-offers/jobs-luxembourg/profession-nurse/page-3",
        ],
        "url_must_contain": "/job-offers/",
        "url_must_not_contain": ["/job-offers/jobs-luxembourg"],
    },
    {
        "name": "MediNation (all employers)",
        "urls": [
            "https://medination.lu/en/job-offers/nurse",
            "https://medination.lu/fr/emploi/infirmier-ere-diplome-e",
        ],
        "url_must_contain": "/job-offers/nurse/",
        "render": True,
    },
    {
        "name": "STM (occupational health)",
        "urls": ["https://www.stm.lu/fr/offres-d-emploi"],
        "url_must_contain": "/node/",
    },
]

# ---------------------------------------------------------------------------
# 2. WHAT COUNTS AS A MATCH  (accents and capitals are ignored)
# ---------------------------------------------------------------------------
# Title must contain one of these to count as a nursing job.
NURSE_WORDS = ["infirmier", "infirmiere", "nurse", "krankenpfleger", "krankenschwester",
               "pflegefach", "soignant"]

# Skip these (not her profile, or always shift work).
EXCLUDE_WORDS = [
    "aide-soignant", "aide soignant", "auxiliary", "auxiliaire",
    "pediatri", "psychiatri", "anesthesi", "bloc operatoire", "ibode", "neonat",
    "sage-femme", "stage", "stagiaire", "apprenti", "en formation",
    "urgence", "reanimation", "reamimation", "salle de reveil", "soins intensifs",
    "maison de soins", "seniorie", "foyer", "residence", "homes pour personnes agees",
    "chef d'unite", "chef de service", "chef adjoint", "medecin",
]

# These make a job a top match (shown with a star).
PRIORITY_WORDS = [
    "consultation", "coordinat", "case manager", "referent", "liaison",
    "oncolog", "cancer", "chimio", "hemato", "diabet", "endocrin",
    "hopital de jour", "policlinique", "ambulatoire", "educat",
    "hygiene", "qualite", "palliatif", "rcp", "plateforme", "specialis",
    "expert", "parkinson", "consultant", "sante au travail",
]

# True  = only alert on starred (priority) jobs.
# False = alert on every nursing job that isn't excluded (stars still shown).
ONLY_PRIORITY = os.getenv("ONLY_PRIORITY", "false").lower() == "true"

# Send a short "still running" email on this weekday when there was nothing new
# (0 = Monday ... 6 = Sunday). Set WEEKLY_HEARTBEAT=false to switch it off.
HEARTBEAT_WEEKDAY = 0
WEEKLY_HEARTBEAT = os.getenv("WEEKLY_HEARTBEAT", "true").lower() == "true"


def norm(text: str) -> str:
    """lower-case, remove accents, squash spaces."""
    text = unicodedata.normalize("NFKD", text or "")
    text = "".join(c for c in text if not unicodedata.combining(c))
    text = text.replace("’", "'")
    return re.sub(r"\s+", " ", text).strip().lower()


def classify(title: str):
    """Return None (skip), 'match' or 'priority'."""
    t = norm(title)
    if not any(w in t for w in NURSE_WORDS):
        return None
    if any(w in t for w in EXCLUDE_WORDS):
        return None
    if any(w in t for w in PRIORITY_WORDS):
        return "priority"
    return None if ONLY_PRIORITY else "match"


def clean_title(title: str) -> str:
    """Remove job-board clutter such as 'View job' and '3w ago'."""
    title = re.sub(r"\b(View job|Voir l'offre|Postuler|Apply)\b", "", title, flags=re.I)
    title = re.sub(r"\b\d+\s?(h|d|w|mo|m|y) ago\b", "", title)
    return re.sub(r"\s+", " ", title).strip(" -–|")


# ---------------------------------------------------------------------------
# 3. FETCHING
# ---------------------------------------------------------------------------
_pw = None
_browser = None


def get_browser():
    global _pw, _browser
    if _browser is None:
        from playwright.sync_api import sync_playwright  # only needed for render sources
        _pw = sync_playwright().start()
        exe = os.getenv("CHROMIUM_PATH")  # optional: use an already-installed Chromium
        _browser = _pw.chromium.launch(executable_path=exe) if exe else _pw.chromium.launch()
    return _browser


def close_browser():
    global _pw, _browser
    if _browser is not None:
        _browser.close()
    if _pw is not None:
        _pw.stop()
    _pw = _browser = None


def fetch_html(url: str, render: bool) -> str:
    if not render:
        for attempt in range(3):
            r = requests.get(url, headers=HEADERS, timeout=30)
            if r.status_code in (429, 500, 502, 503, 504) and attempt < 2:
                time.sleep(10 * (attempt + 1))  # site is busy: wait and try again
                continue
            r.raise_for_status()
            return r.text
    page = get_browser().new_page(
        user_agent=HEADERS["User-Agent"],
        extra_http_headers={"Accept-Language": HEADERS["Accept-Language"]},
    )
    try:
        resp = page.goto(url, wait_until="networkidle", timeout=60000)
        page.wait_for_timeout(2000)
        if resp is not None and resp.status >= 400:
            raise RuntimeError(f"HTTP {resp.status} (site blocked the check)")
        return page.content()
    finally:
        page.close()


def extract_jobs(html: str, base_url: str, must_contain: str, must_not_contain=()):
    """Find every link that looks like a job ad and return (title, url) pairs."""
    soup = BeautifulSoup(html, "html.parser")
    jobs = {}
    for a in soup.find_all("a", href=True):
        url = urldefrag(urljoin(base_url, a["href"]))[0]
        if must_contain not in url or any(x in url for x in must_not_contain):
            continue
        title = a.get_text(" ", strip=True) or a.get("title", "")
        title = clean_title(title)
        if len(title) < 6:
            continue
        # keep the longest text found for the same link
        if len(title) > len(jobs.get(url, "")):
            jobs[url] = title
    return [(t, u) for u, t in jobs.items()]


# ---------------------------------------------------------------------------
# 4. ALERTS (email)
# ---------------------------------------------------------------------------
def email_settings():
    user, pwd, to = os.getenv("SMTP_USER"), os.getenv("SMTP_PASSWORD"), os.getenv("EMAIL_TO")
    if not (user and pwd and to):
        return None
    return {
        "host": os.getenv("SMTP_HOST") or "smtp.gmail.com",
        "port": int(os.getenv("SMTP_PORT") or 465),
        "user": user,
        "password": pwd.replace(" ", ""),  # Google shows app passwords with spaces
        "to": [x.strip() for x in to.split(",") if x.strip()],
    }


def send_email(subject: str, text: str, html: str) -> bool:
    """Return True if sent, False if email is not configured. Raises on send errors."""
    cfg = email_settings()
    if cfg is None:
        return False
    msg = EmailMessage()
    msg["Subject"] = subject
    msg["From"] = f"Nurse job watcher <{cfg['user']}>"
    msg["To"] = ", ".join(cfg["to"])
    msg.set_content(text)
    msg.add_alternative(html, subtype="html")
    if cfg["port"] == 465:
        with smtplib.SMTP_SSL(cfg["host"], cfg["port"], timeout=60) as s:
            s.login(cfg["user"], cfg["password"])
            s.send_message(msg)
    else:
        with smtplib.SMTP(cfg["host"], cfg["port"], timeout=60) as s:
            s.starttls()
            s.login(cfg["user"], cfg["password"])
            s.send_message(msg)
    return True


def esc(s: str) -> str:
    return s.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;").replace('"', "&quot;")


def build_email(new_jobs, errors, first_run):
    jobs = sorted(new_jobs, key=lambda j: (j["level"] != "priority", j["source"], j["title"]))
    n_star = sum(j["level"] == "priority" for j in jobs)
    subject = f"🩺 {len(jobs)} new nursing job(s) in Luxembourg" + (f" — ⭐ {n_star} top match" if n_star else "")

    intro = "First run — here is everything open right now." if first_run else ""
    text_lines = [intro, ""] if intro else []
    html_rows = []
    for j in jobs:
        mark = "⭐" if j["level"] == "priority" else "•"
        text_lines += [f"{mark} {j['title']}", f"   {j['source']}", f"   {j['url']}", ""]
        weight = "bold" if j["level"] == "priority" else "normal"
        html_rows.append(
            f'<li style="margin:0 0 10px 0;list-style:none">{mark} '
            f'<a href="{esc(j["url"])}" style="font-weight:{weight}">{esc(j["title"])}</a><br>'
            f'<span style="color:#666;font-size:13px">{esc(j["source"])}</span></li>'
        )
    if errors:
        text_lines += ["", "Could not check today: " + ", ".join(errors)]

    html = (
        '<div style="font-family:Arial,sans-serif;font-size:15px;line-height:1.4">'
        + (f"<p>{esc(intro)}</p>" if intro else "")
        + f"<p><b>{len(jobs)} new nursing job(s)</b>"
        + (f" — ⭐ = top match for her profile ({n_star})" if n_star else "")
        + "</p>"
        + '<ul style="padding:0">' + "".join(html_rows) + "</ul>"
        + (f'<p style="color:#a60">⚠️ Could not check today: {esc(", ".join(errors))}</p>' if errors else "")
        + "</div>"
    )
    return subject, "\n".join(text_lines), html


def build_heartbeat(total_open, errors):
    subject = "🩺 Nurse job watcher: no new jobs this week"
    text = (f"The job watcher is running. Nothing new since the last alert.\n"
            f"Matching jobs currently open: {total_open}.")
    if errors:
        text += "\nCould not check today: " + ", ".join(errors)
    html = "<p>" + esc(text).replace("\n", "<br>") + "</p>"
    return subject, text, html


# ---------------------------------------------------------------------------
# 5. MAIN
# ---------------------------------------------------------------------------
def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true", help="print only, no email, no save")
    args = ap.parse_args()

    seen = json.loads(SEEN_FILE.read_text()) if SEEN_FILE.exists() else {}
    first_run = not seen
    found, errors = [], []

    try:
        for src in SOURCES:
            count = 0
            for url in src["urls"]:
                try:
                    html = fetch_html(url, src.get("render", False))
                except Exception as e:  # one broken site must not stop the rest
                    print(f"[!] {src['name']}: {url} -> {str(e).splitlines()[0][:200]}", file=sys.stderr)
                    if src["name"] not in errors:
                        errors.append(src["name"])
                    continue
                for title, job_url in extract_jobs(html, url, src["url_must_contain"],
                                                   src.get("url_must_not_contain", ())):
                    level = classify(title)
                    if level:
                        found.append({"title": title, "url": job_url, "source": src["name"], "level": level})
                        count += 1
                time.sleep(1.5)  # be polite
            print(f"{src['name']}: {count} matching job(s)")
    finally:
        close_browser()

    # de-duplicate by link
    unique = {j["url"]: j for j in found}
    new_jobs = [j for u, j in unique.items() if u not in seen]

    print(f"\nTotal matching: {len(unique)} | new: {len(new_jobs)}")
    for j in new_jobs:
        print(("⭐ " if j["level"] == "priority" else "• ") + f"{j['title']}  [{j['source']}]\n   {j['url']}")

    if args.dry_run:
        return 0

    send_failed = False
    try:
        if new_jobs:
            sent = send_email(*build_email(new_jobs, errors, first_run))
        elif len(errors) == len(SOURCES):
            sent = send_email("⚠️ Nurse job watcher could not reach any site today",
                              "It will try again tomorrow.", "<p>It will try again tomorrow.</p>")
        elif WEEKLY_HEARTBEAT and dt.date.today().weekday() == HEARTBEAT_WEEKDAY:
            sent = send_email(*build_heartbeat(len(unique), errors))
        else:
            sent = True
        if not sent:
            print("\n(Email not set up — set SMTP_USER, SMTP_PASSWORD and EMAIL_TO to get alerts.)")
    except Exception as e:
        # Don't mark these jobs as seen, so they are emailed again on the next run.
        print(f"\n[!] Sending the email failed: {e}", file=sys.stderr)
        send_failed = True

    today = dt.date.today().isoformat()
    for u, j in unique.items():
        if send_failed and u not in seen:
            continue
        seen.setdefault(u, {"title": j["title"], "source": j["source"], "first_seen": today})
    SEEN_FILE.write_text(json.dumps(seen, indent=2, ensure_ascii=False) + "\n")

    # Touch a file once a month so GitHub keeps the daily schedule active
    # (it pauses schedules in repositories with no commits for 60 days).
    month = today[:7]
    if not LAST_RUN_FILE.exists() or not LAST_RUN_FILE.read_text().startswith(month):
        LAST_RUN_FILE.write_text(today + "\n")

    return 1 if send_failed else 0


if __name__ == "__main__":
    sys.exit(main())
