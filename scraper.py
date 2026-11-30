"""
Luxembourg nurse job watcher.

Checks hospital and job-board pages, keeps nursing jobs that fit the profile
(day-time, consultation / coordination / oncology / diabetes ...), remembers
what was already seen in seen.json, and sends NEW jobs to Telegram.

Run:  python scraper.py            (normal run, alerts on new jobs)
      python scraper.py --dry-run  (print matches, send nothing, save nothing)
"""

import argparse
import json
import os
import re
import sys
import time
import unicodedata
from pathlib import Path
from urllib.parse import urljoin, urldefrag

import requests
from bs4 import BeautifulSoup

HERE = Path(__file__).parent
SEEN_FILE = HERE / "seen.json"

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/124.0 Safari/537.36"
    ),
    "Accept-Language": "fr-LU,fr;q=0.9,en;q=0.8",
}

# ---------------------------------------------------------------------------
# 1. WHERE TO LOOK
#    url_must_contain: only links whose address contains this text are jobs.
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
        "name": "CHdN (Ettelbruck / Wiltz)",
        "urls": ["https://www.chdn.lu/collaborateur/postuler-au-chdn/post-vacants/"],
        "url_must_contain": "skeeled.com/offer",
        "render": True,
    },
    {
        "name": "CHEM (Esch / Dudelange / Niederkorn)",
        "urls": ["https://alleyesonme.jobs/en/company/centre-hospitalier-emile-mayrisch-chem/jobs"],
        "url_must_contain": "/jobs/",
    },
    {
        "name": "Hôpitaux Robert Schuman (Luxembourg City)",
        "urls": ["https://recrutement.hs.lu/fr/annonces"],
        "url_must_contain": "/annonce/",
        "render": True,
    },
    {
        "name": "Stëftung Hëllef Doheem",
        "urls": ["https://alleyesonme.jobs/company/steftung-hellef-doheem/jobs"],
        "url_must_contain": "/jobs/",
    },
    {
        "name": "Moovijob (all employers)",
        "urls": [
            "https://en.moovijob.com/job-offers/jobs-luxembourg/profession-nurse",
            "https://en.moovijob.com/job-offers/jobs-luxembourg/profession-nurse/page-2",
            "https://en.moovijob.com/job-offers/jobs-luxembourg/profession-nurse/page-3",
        ],
        "url_must_contain": "/job-offers/",
    },
    {
        "name": "MediNation (all employers)",
        "urls": [
            "https://medination.lu/en/job-offers/nurse",
            "https://medination.lu/fr/emploi/infirmier-ere-diplome-e",
        ],
        "url_must_contain": "/job-offers/nurse/",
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
NURSE_WORDS = ["infirmier", "infirmiere", "nurse", "krankenpfleger", "pflegefach", "soignant"]

# Skip these (not her profile, or always shift work).
EXCLUDE_WORDS = [
    "aide-soignant", "aide soignant", "pediatri", "psychiatri", "anesthesi",
    "bloc operatoire", "ibode", "neonat", "sage-femme", "stage", "stagiaire",
    "apprenti", "en formation", "urgence", "reanimation", "salle de reveil",
    "soins intensifs", "maison de soins", "seniorie", "foyer", "residence",
    "chef d'unite", "chef de service", "medecin",
]

# These make a job a top match (shown with a star).
PRIORITY_WORDS = [
    "consultation", "coordinat", "case manager", "referent", "liaison",
    "oncolog", "cancer", "chimio", "hemato", "diabet", "endocrin",
    "hopital de jour", "policlinique", "ambulatoire", "education", "educat",
    "hygiene", "qualite", "palliatif", "rcp", "plateforme", "specialis",
    "expert", "parkinson", "consultant", "sante au travail",
]

# True  = only alert on starred (priority) jobs.
# False = alert on every nursing job that isn't excluded (stars still shown).
ONLY_PRIORITY = os.getenv("ONLY_PRIORITY", "false").lower() == "true"


def norm(text: str) -> str:
    """lower-case, remove accents, squash spaces."""
    text = unicodedata.normalize("NFKD", text or "")
    text = "".join(c for c in text if not unicodedata.combining(c))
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


# ---------------------------------------------------------------------------
# 3. FETCHING
# ---------------------------------------------------------------------------
_browser = None


def fetch_html(url: str, render: bool) -> str:
    if not render:
        r = requests.get(url, headers=HEADERS, timeout=30)
        r.raise_for_status()
        return r.text
    global _browser
    if _browser is None:
        from playwright.sync_api import sync_playwright  # only needed for render sources
        _pw = sync_playwright().start()
        _browser = _pw.chromium.launch()
    page = _browser.new_page(extra_http_headers={"Accept-Language": HEADERS["Accept-Language"]})
    try:
        page.goto(url, wait_until="networkidle", timeout=60000)
        page.wait_for_timeout(2000)
        return page.content()
    finally:
        page.close()


def extract_jobs(html: str, base_url: str, must_contain: str):
    """Find every link that looks like a job ad and return (title, url) pairs."""
    soup = BeautifulSoup(html, "html.parser")
    jobs = {}
    for a in soup.find_all("a", href=True):
        url = urldefrag(urljoin(base_url, a["href"]))[0]
        if must_contain not in url:
            continue
        title = a.get_text(" ", strip=True) or a.get("title", "")
        title = re.sub(r"\s+", " ", title).strip()
        if len(title) < 6 or title.lower() in {"view job", "voir l'offre", "postuler", "apply"}:
            continue
        # keep the longest text found for the same link
        if len(title) > len(jobs.get(url, "")):
            jobs[url] = title
    return [(t, u) for u, t in jobs.items()]


# ---------------------------------------------------------------------------
# 4. ALERTS
# ---------------------------------------------------------------------------
def send_telegram(text: str) -> bool:
    token, chat = os.getenv("TELEGRAM_BOT_TOKEN"), os.getenv("TELEGRAM_CHAT_ID")
    if not token or not chat:
        return False
    for chunk in [text[i:i + 3900] for i in range(0, len(text), 3900)]:
        r = requests.post(
            f"https://api.telegram.org/bot{token}/sendMessage",
            json={"chat_id": chat, "text": chunk, "parse_mode": "HTML",
                  "disable_web_page_preview": True},
            timeout=30,
        )
        r.raise_for_status()
    return True


def html_escape(s: str) -> str:
    return s.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def build_message(new_jobs, errors):
    lines = [f"<b>🩺 {len(new_jobs)} new nursing job(s) in Luxembourg</b>", ""]
    for job in sorted(new_jobs, key=lambda j: (j["level"] != "priority", j["source"])):
        star = "⭐ " if job["level"] == "priority" else "• "
        lines.append(f'{star}<a href="{job["url"]}">{html_escape(job["title"])}</a>')
        lines.append(f"   <i>{html_escape(job['source'])}</i>")
    if errors:
        lines += ["", "⚠️ Could not check: " + ", ".join(errors)]
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# 5. MAIN
# ---------------------------------------------------------------------------
def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true", help="print only, no alert, no save")
    args = ap.parse_args()

    seen = json.loads(SEEN_FILE.read_text()) if SEEN_FILE.exists() else {}
    first_run = not seen
    found, errors = [], []

    for src in SOURCES:
        count = 0
        for url in src["urls"]:
            try:
                html = fetch_html(url, src.get("render", False))
            except Exception as e:  # one broken site must not stop the rest
                print(f"[!] {src['name']}: {url} -> {e}", file=sys.stderr)
                if src["name"] not in errors:
                    errors.append(src["name"])
                continue
            for title, job_url in extract_jobs(html, url, src["url_must_contain"]):
                level = classify(title)
                if level:
                    found.append({"title": title, "url": job_url, "source": src["name"], "level": level})
                    count += 1
            time.sleep(1.5)  # be polite
        print(f"{src['name']}: {count} matching job(s)")

    # de-duplicate by link
    unique = {j["url"]: j for j in found}
    new_jobs = [j for u, j in unique.items() if u not in seen]

    print(f"\nTotal matching: {len(unique)} | new: {len(new_jobs)}")
    for j in new_jobs:
        print(("⭐ " if j["level"] == "priority" else "• ") + f"{j['title']}  [{j['source']}]\n   {j['url']}")

    if args.dry_run:
        return

    if new_jobs:
        msg = build_message(new_jobs, errors)
        if first_run:
            msg = "First run — here is everything open right now.\n\n" + msg
        if not send_telegram(msg):
            print("\n(Telegram not set up — set TELEGRAM_BOT_TOKEN and TELEGRAM_CHAT_ID to get alerts.)")
    elif errors and len(errors) == len(SOURCES):
        send_telegram("⚠️ Job watcher could not reach any site today. It will try again tomorrow.")

    today = time.strftime("%Y-%m-%d")
    for u, j in unique.items():
        seen.setdefault(u, {"title": j["title"], "source": j["source"], "first_seen": today})
    SEEN_FILE.write_text(json.dumps(seen, indent=2, ensure_ascii=False))

    if _browser is not None:
        _browser.close()


if __name__ == "__main__":
    main()
