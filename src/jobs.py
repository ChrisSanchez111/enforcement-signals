"""Scan public job boards for remediation and financial-crime hiring at tracker targets.

Why: a bank or fintech that has been told to fix its compliance program usually hires
for it, and the job posts say so ("consent order", "remediation", "lookback", "MRA").
A burst of fraud, AML or KYC roles is a weaker version of the same signal.

Sources (all public, no login): Greenhouse, Lever, Ashby, SmartRecruiters and
Workable job-board APIs, plus Workday career sites when a board is pinned in
data/job_watch.json (Workday URLs can't be guessed from a company name).

Accuracy rules
- A board pinned in job_watch.json is trusted. A guessed board is labeled
  "guessed", and one with fewer than SUSPECT_MAX open roles is flagged so a
  wrong-company match isn't read as "no hiring".
- "remediation" needs a strong phrase (consent order, lookback, MRA, enforcement
  action, regulatory findings) or "remediation" next to another signal. Routine
  phrases like "partner bank" or "examiner" alone don't count.
- Sales, marketing, recruiting and security/IT-compliance titles aren't counted.
Targets: best-fit (icp) entries in docs/data.json, plus data/job_watch.json.
Existing Sardine customers are skipped.

Output
- docs/jobs.json               per-company hiring signals (feeds the weekly email)
- data/job_boards_cache.json   which ATS board each company uses (found once, rechecked monthly)

Standard library only.
"""
from __future__ import annotations

import html
import json
import re
import sys
import urllib.error
import urllib.request
from datetime import date, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DATA_IN = ROOT / "docs" / "data.json"
WATCH = ROOT / "data" / "job_watch.json"
CUSTOMERS = ROOT / "data" / "known_customers.json"
CACHE = ROOT / "data" / "job_boards_cache.json"
OUT = ROOT / "docs" / "jobs.json"

USER_AGENT = "enforcement-signals (independent research project; github.com/ChrisSanchez111/enforcement-signals)"
RECHECK_DAYS = 30  # retry companies with no board found after this many days

SUSPECT_MAX = 5  # a guessed board with fewer open roles than this may be the wrong company
DETAIL_MAX = 60  # most job pages fetched per board when the list has no descriptions

BOARDS = {
    "greenhouse": "https://boards-api.greenhouse.io/v1/boards/{slug}/jobs?content=true",
    "lever": "https://api.lever.co/v0/postings/{slug}?mode=json",
    "ashby": "https://api.ashbyhq.com/posting-api/job-board/{slug}",
    "smartrecruiters": "https://api.smartrecruiters.com/v1/companies/{slug}/postings?limit=100",
    "workable": "https://apply.workable.com/api/v1/widget/accounts/{slug}?details=true",
}
GUESSABLE = ["greenhouse", "lever", "ashby", "smartrecruiters", "workable"]
# Workday is pinned only: {"ats": "workday", "host": "acme.wd5.myworkdayjobs.com", "tenant": "acme", "site": "External"}
WORKDAY_LIST = "https://{host}/wday/cxs/{tenant}/{site}/jobs"
WORKDAY_JOB = "https://{host}/wday/cxs/{tenant}/{site}{path}"
WORKDAY_PAGE = "https://{host}/en-US/{site}{path}"

# A role counts only if its title is a financial-crime role.
ROLE_TERMS = [
    r"\bbsa\b", r"\baml\b", r"anti[- ]money", r"money laundering", r"\bkyc\b", r"\bkyb\b",
    r"\bfraud\b", r"financial crimes?", r"fin ?crime", r"\bsanctions?\b", r"\bofac\b",
    r"transaction monitoring", r"\bcompliance\b", r"\bfiu\b", r"due diligence", r"\bedd\b",
    r"third[- ]party risk", r"\bchargebacks?\b", r"\bdisputes?\b", r"trust (and|&) safety",
]
# Titles that match a role term but aren't financial-crime work.
EXCLUDE_TITLE = re.compile(
    r"account executive|\bsales\b|business development|\bsdr\b|\bbdr\b|marketing|recruit|"
    r"security compliance|\bgrc\b|soc ?2|\biso\b|\bpci\b|\bit compliance|technical compliance|cyber", re.I)
# Phrases in the title or description that point to remediation, not routine hiring.
REMEDIATION_TERMS = {
    "consent order": r"consent order",
    "remediation": r"remediat",
    "lookback": r"look[- ]?back",
    "MRA": r"\bmrias?\b|\bmras?\b|matters requiring (immediate )?attention",
    "regulatory findings": r"(regulatory|exam(ination)?|audit) (findings|issues)",
    "enforcement action": r"enforcement action|cease[- ]and[- ]desist|written agreement",
    "sponsor/partner bank": r"(sponsor|partner) bank",
    "regulator-facing": r"regulator[- ]facing|regulatory exams?|examiner",
}
STRONG = {"consent order", "lookback", "MRA", "regulatory findings", "enforcement action"}
WEAK = {"sponsor/partner bank", "regulator-facing"}
ROLE_RE = re.compile("|".join(ROLE_TERMS), re.I)
REMEDIATION_RE = {k: re.compile(v, re.I) for k, v in REMEDIATION_TERMS.items()}
BUILDOUT_MIN = 3  # this many open financial-crime roles at once = team build-out


def clean_name(name: str) -> str:
    """'Evolve Bank & Trust (West Memphis, AR)' -> 'Evolve Bank & Trust'; 'Circle (USDC)' -> 'Circle'."""
    name = re.sub(r"\s*\(.*?\)", "", name)
    name = re.sub(r",?\s+(N\.A\.|Inc\.?|LLC|Ltd\.?)$", "", name, flags=re.I)
    return name.strip()


def slug_candidates(name: str) -> list[str]:
    base = clean_name(name).lower().replace("&", "and")
    words = re.findall(r"[a-z0-9]+", base)
    if not words:
        return []
    out = ["".join(words), "-".join(words), words[0]]
    trimmed = [w for w in words if w not in {"bank", "and", "trust", "the", "financial", "foundation", "development"}]
    if trimmed:
        out += ["".join(trimmed), "-".join(trimmed)]
    seen, uniq = set(), []
    for s in out:
        if s and s not in seen:
            seen.add(s)
            uniq.append(s)
    return uniq


def fetch_json(url: str, body: dict | None = None):
    headers = {"User-Agent": USER_AGENT, "Accept": "application/json"}
    data = None
    if body is not None:
        data = json.dumps(body).encode()
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=data, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=45) as r:
            return json.loads(r.read().decode("utf-8", "replace"))
    except (urllib.error.HTTPError, urllib.error.URLError, TimeoutError, ValueError):
        return None


def strip_html(text: str) -> str:
    text = html.unescape(text or "")
    text = re.sub(r"<[^>]+>", " ", text)
    return re.sub(r"\s+", " ", html.unescape(text)).strip()


def parse_board(ats: str, payload) -> list[dict]:
    """Normalize each ATS's response to [{title, url, location, text}]."""
    jobs = []
    if ats == "greenhouse" and isinstance(payload, dict):
        for j in payload.get("jobs", []):
            jobs.append({
                "title": j.get("title", ""),
                "url": j.get("absolute_url", ""),
                "location": (j.get("location") or {}).get("name", ""),
                "text": strip_html(j.get("content", "")),
            })
    elif ats == "lever" and isinstance(payload, list):
        for j in payload:
            parts = [j.get("descriptionPlain") or strip_html(j.get("description", ""))]
            for block in j.get("lists", []) or []:
                parts.append(strip_html(block.get("content", "")))
            parts.append(j.get("additionalPlain") or "")
            jobs.append({
                "title": j.get("text", ""),
                "url": j.get("hostedUrl", ""),
                "location": (j.get("categories") or {}).get("location", ""),
                "text": " ".join(p for p in parts if p),
            })
    elif ats == "ashby" and isinstance(payload, dict):
        for j in payload.get("jobs", []):
            if j.get("isListed") is False:
                continue
            jobs.append({
                "title": j.get("title", ""),
                "url": j.get("jobUrl", "") or j.get("applyUrl", ""),
                "location": j.get("location", ""),
                "text": j.get("descriptionPlain") or strip_html(j.get("descriptionHtml", "")),
            })
    elif ats == "workable" and isinstance(payload, dict):
        for j in payload.get("jobs", []):
            loc = ", ".join(x for x in (j.get("city"), j.get("country")) if x)
            jobs.append({
                "title": j.get("title", ""),
                "url": j.get("url") or j.get("shortlink", ""),
                "location": loc,
                "text": strip_html(j.get("description", "")),
            })
    elif ats == "smartrecruiters" and isinstance(payload, dict):
        for j in payload.get("content", []):
            loc = j.get("location") or {}
            company = (j.get("company") or {}).get("identifier", "")
            jobs.append({
                "title": j.get("name", ""),
                "url": f"https://jobs.smartrecruiters.com/{company}/{j.get('id', '')}" if company else "",
                "location": ", ".join(x for x in (loc.get("city"), loc.get("country")) if x),
                "text": "",
                "detail": j.get("ref", ""),
            })
    elif ats == "workday" and isinstance(payload, dict):
        for j in payload.get("jobPostings", []):
            jobs.append({
                "title": j.get("title", ""),
                "url": "",
                "location": j.get("locationsText", ""),
                "text": "",
                "path": j.get("externalPath", ""),
            })
    return jobs


def detail_text(ats: str, payload) -> str:
    """Description text from a single-job response (SmartRecruiters or Workday)."""
    if not isinstance(payload, dict):
        return ""
    if ats == "smartrecruiters":
        sections = ((payload.get("jobAd") or {}).get("sections") or {}).values()
        return " ".join(strip_html(sec.get("text", "")) for sec in sections if isinstance(sec, dict))
    if ats == "workday":
        return strip_html((payload.get("jobPostingInfo") or {}).get("jobDescription", ""))
    return ""


def fetch_board(board: dict) -> list[dict]:
    """Fetch and normalize one board. Lists without descriptions get job pages fetched
    only for financial-crime titles, so a board costs a handful of requests at most."""
    ats = board["ats"]
    if ats == "workday":
        base = {k: board.get(k, "") for k in ("host", "tenant", "site")}
        jobs, offset = [], 0
        while offset < 400:
            page = fetch_json(WORKDAY_LIST.format(**base), {"limit": 20, "offset": offset, "searchText": ""})
            got = parse_board("workday", page)
            jobs += got
            if len(got) < 20:
                break
            offset += 20
        fetched = 0
        for j in jobs:
            j["url"] = WORKDAY_PAGE.format(path=j["path"], **base)
            if fetched < DETAIL_MAX and ROLE_RE.search(j["title"]):
                j["text"] = detail_text("workday", fetch_json(WORKDAY_JOB.format(path=j["path"], **base)))
                fetched += 1
        return jobs
    if ats == "smartrecruiters":
        jobs, offset = [], 0
        while offset < 1000:  # the API returns at most 100 per page
            page = fetch_json(BOARDS[ats].format(slug=board["slug"]) + f"&offset={offset}")
            got = parse_board(ats, page)
            jobs += got
            if len(got) < 100:
                break
            offset += 100
        fetched = 0
        for j in jobs:
            if fetched < DETAIL_MAX and j.get("detail") and ROLE_RE.search(j["title"]):
                j["text"] = detail_text("smartrecruiters", fetch_json(j["detail"]))
                fetched += 1
        return jobs
    return parse_board(ats, fetch_json(BOARDS[ats].format(slug=board["slug"])))


def board_url(board: dict) -> str:
    if board["ats"] == "workday":
        return f"https://{board.get('host')}/en-US/{board.get('site')}"
    return BOARDS[board["ats"]].format(slug=board["slug"]).split("?")[0]


def classify(job: dict) -> dict | None:
    """Return the job with its signals if it's a financial-crime role, else None."""
    if not ROLE_RE.search(job["title"]) or EXCLUDE_TITLE.search(job["title"]):
        return None
    hay = f"{job['title']} {job['text']}"
    signals = [label for label, rx in REMEDIATION_RE.items() if rx.search(hay)]
    return {"title": job["title"], "url": job["url"], "location": job["location"], "signals": signals}


def is_remediation(signals: list[str]) -> bool:
    """Strong phrase, or 'remediation' alongside any other signal."""
    sig = set(signals)
    return bool(sig & STRONG) or ("remediation" in sig and len(sig) > 1)


def as_boards(pin) -> list[dict]:
    """job_watch 'board' may be one board or a list of candidates to try in order."""
    if not pin:
        return []
    return [b for b in (pin if isinstance(pin, list) else [pin]) if b.get("ats")]


def find_board(name: str, pins=None, cached: dict | None = None):
    """Returns (board, jobs, match) or None. match is 'pinned' or 'guessed'.
    Pinned boards are tried alone: if none answers, nothing is guessed, so a bad pin
    shows up as a failure instead of quietly matching another company."""
    pinned = as_boards(pins)
    if pinned:
        for b in pinned:
            jobs = fetch_board(b)
            if jobs:
                return b, jobs, "pinned"
        return None
    if cached and cached.get("ats"):
        b = {"ats": cached["ats"], "slug": cached["slug"]}
        jobs = fetch_board(b)
        if len(jobs) >= SUSPECT_MAX:
            return b, jobs, "guessed"
    # Try every guess and keep the biggest board: the real company's board is
    # usually far larger than a same-named stranger's.
    best = None
    for slug in slug_candidates(name):
        for ats in GUESSABLE:
            b = {"ats": ats, "slug": slug}
            jobs = fetch_board(b)
            if jobs and (best is None or len(jobs) > len(best[1])):
                best = (b, jobs, "guessed")
    return best


def summarize(name: str, board: dict, jobs: list[dict], match: str = "pinned") -> dict:
    hits = [c for c in (classify(j) for j in jobs) if c]
    remediation = [h for h in hits if is_remediation(h["signals"])]
    if remediation:
        level = "remediation"
    elif len(hits) >= BUILDOUT_MIN:
        level = "build-out"
    elif hits:
        level = "hiring"
    else:
        level = "none"
    hits.sort(key=lambda h: (-is_remediation(h["signals"]), -len(h["signals"]), h["title"]))
    out = {
        "company": name,
        "ats": board["ats"],
        "board": board_url(board),
        "match": match,
        "open_roles": len(jobs),
        "fincrime_roles": len(hits),
        "remediation_roles": len(remediation),
        "level": level,
        "jobs": hits[:10],
    }
    if match == "guessed" and len(jobs) < SUSPECT_MAX:
        out["suspect_match"] = True
    return out


def load_targets() -> list[dict]:
    customers = set()
    if CUSTOMERS.exists():
        customers = {c.lower() for c in json.loads(CUSTOMERS.read_text())["customers"]}
    pins = {}
    if WATCH.exists():
        for w in json.loads(WATCH.read_text()).get("companies", []):
            if w.get("board"):
                pins[w["name"].lower()] = w["board"]
    targets, seen = [], set()
    if DATA_IN.exists():
        for a in json.loads(DATA_IN.read_text()).get("actions", []):
            if not a.get("icp") or a.get("customer"):
                continue
            name = clean_name(a["institution"])
            if name.lower() in seen or name.lower() in customers:
                continue
            seen.add(name.lower())
            targets.append({"name": name, "source": "tracker", "via": a.get("via"), "hint": pins.get(name.lower())})
    if WATCH.exists():
        for w in json.loads(WATCH.read_text()).get("companies", []):
            name = w["name"]
            if name.lower() in seen or name.lower() in customers:
                continue
            seen.add(name.lower())
            targets.append({"name": name, "source": "watch", "hint": w.get("board")})
    return targets


def run(today: date | None = None) -> dict:
    today = today or date.today()
    cache = json.loads(CACHE.read_text()) if CACHE.exists() else {}
    results, missing = [], []
    pin_failed = []
    for t in load_targets():
        key = t["name"].lower()
        entry = cache.get(key) or {}
        if not t.get("hint") and entry and not entry.get("ats"):
            checked = date.fromisoformat(entry.get("checked", "2000-01-01"))
            if (today - checked).days < RECHECK_DAYS:
                missing.append(t["name"])
                continue
        found = find_board(t["name"], t.get("hint"), entry)
        if not found:
            if t.get("hint"):
                pin_failed.append(t["name"])
            else:
                cache[key] = {"ats": None, "slug": None, "checked": today.isoformat()}
                missing.append(t["name"])
            continue
        board, jobs, match = found
        if match == "guessed":
            cache[key] = {"ats": board["ats"], "slug": board["slug"], "checked": today.isoformat()}
        s = summarize(t["name"], board, jobs, match)
        s["source"] = t["source"]
        if t.get("via"):
            s["via"] = t["via"]
        results.append(s)
    order = {"remediation": 0, "build-out": 1, "hiring": 2, "none": 3}
    results.sort(key=lambda r: (order[r["level"]], -r["remediation_roles"], -r["fincrime_roles"]))
    out = {
        "generated": today.isoformat(),
        "note": ("Public job-board APIs (Greenhouse, Lever, Ashby, SmartRecruiters, Workable; Workday when pinned). "
                 "'match: guessed' boards were found by company name; 'suspect_match' ones may be the wrong company. "
                 "iCIMS and companies' own career sites aren't covered."),
        "companies": results,
        "no_board_found": sorted(missing),
        "pinned_board_failed": sorted(pin_failed),
    }
    OUT.write_text(json.dumps(out, indent=2) + "\n")
    CACHE.write_text(json.dumps(dict(sorted(cache.items())), indent=2) + "\n")
    return out


if __name__ == "__main__":
    o = run()
    flagged = [c for c in o["companies"] if c["level"] in ("remediation", "build-out")]
    print(f"{len(o['companies'])} boards scanned, {len(flagged)} flagged, {len(o['no_board_found'])} with no public board, "
          f"{len(o['pinned_board_failed'])} pinned boards failed")
    sys.exit(0)
