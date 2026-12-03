"""Collect FDIC enforcement orders from its Enforcement Decisions and Orders site.

The FDIC publishes one list a month, usually on the last Friday, covering the
orders it issued the month before. orders.fdic.gov shows each list at

    https://orders.fdic.gov/s/press-release-orders?prYear=2026&prMonth=11&prDate=27

as a table: Respondent | Bank Name | City | St | Category | Type | Issued | Docket No.

The site is a Salesforce app that only fills in the table in a real browser, so
the GitHub Action opens it with headless Chromium (Playwright). Each row's text
is parsed here, with no browser needed, so the parsing is unit-tested.

We keep orders against banks (not individuals), and we read "Termination of
Action" rows so orders the FDIC has lifted drop off the list.
"""
from __future__ import annotations

import calendar
import re
from datetime import date, datetime, timedelta

LIST_URL = "https://orders.fdic.gov/s/press-release-orders?prYear={y}&prMonth={m}&prDate={d}"
DOCKET = re.compile(r"^FDIC-\d{2}-\d{3,5}[a-z]*$", re.I)
US_DATE = re.compile(r"^\d{1,2}/\d{1,2}/\d{4}$")
STATE = re.compile(r"^[A-Z]{2}$")

# FDIC "Type" -> action wording the scorer understands. Anything not here (prohibitions,
# termination of insurance, Section 19 waivers) isn't a buying signal for a bank.
TYPE_MAP = [
    (re.compile(r"cease and desist|consent order", re.I), "Consent order"),
    (re.compile(r"civil money penalt", re.I), "Civil money penalty"),
    (re.compile(r"written agreement", re.I), "Written agreement"),
    (re.compile(r"prompt corrective", re.I), "Prompt corrective action directive"),
]


def candidate_dates(year: int, month: int, today: date) -> list[date]:
    """Likely release dates in a month: Fridays first, latest first, then other late weekdays."""
    last = calendar.monthrange(year, month)[1]
    days = [date(year, month, d) for d in range(last, max(last - 16, 0), -1)]
    days = [d for d in days if d.weekday() < 5 and d <= today]
    return [d for d in days if d.weekday() == 4] + [d for d in days if d.weekday() != 4]


def release_months(today: date, n: int = 13) -> list[tuple[int, int]]:
    out, y, m = [], today.year, today.month
    for _ in range(n):
        out.append((y, m))
        y, m = (y - 1, 12) if m == 1 else (y, m - 1)
    return out


def parse_row(text: str) -> dict | None:
    """One table row's text (cells split by tabs or newlines) -> dict, or None for header/junk rows."""
    cells = [c.strip() for c in re.split(r"[\t\n]+", text or "") if c.strip()]
    dk = next((i for i, c in enumerate(cells) if DOCKET.match(c)), None)
    st = next((i for i, c in enumerate(cells) if STATE.match(c)), None)
    if dk is None or st is None or st < 2 or dk < st + 3:
        return None
    issued = next((c for c in cells[st + 1:dk + 1] if US_DATE.match(c)), "")
    between = [c for c in cells[st + 1:dk] if not US_DATE.match(c)]
    return {
        "respondent": cells[st - 3] if st >= 3 else cells[st - 2],
        "bank": cells[st - 2],
        "city": cells[st - 1],
        "state": cells[st],
        "category": between[0] if between else "",
        "type": between[1] if len(between) > 1 else "",
        "issued": issued,
        "docket": cells[dk],
    }


def is_bank_row(row: dict) -> bool:
    """Orders against the bank itself, not against a person affiliated with it."""
    norm = lambda s: re.sub(r"[^a-z]", "", s.lower())
    return norm(row["respondent"]) == norm(row["bank"])


def place(row: dict) -> str:
    return f"{row['bank']} ({row['city'].title()}, {row['state']})"


def to_action(row: dict, list_url: str) -> dict | None:
    if not is_bank_row(row) or re.search(r"terminat", row["category"], re.I):
        return None
    action = next((name for rx, name in TYPE_MAP if rx.search(row["type"])), None)
    if not action:
        return None
    try:
        issued = datetime.strptime(row["issued"], "%m/%d/%Y").date().isoformat()
    except ValueError:
        return None
    return {
        "institution": place(row),
        "regulator": "FDIC",
        "action": action,
        "date": issued,
        "summary": "",
        "docket": row["docket"],
        "url": row.get("pdf") or list_url,
        "source": "FDIC orders site (automated)",
    }


def terminations(rows: list[dict]) -> list[dict]:
    return [{"institution": place(r), "regulator": "FDIC", "date": r["issued"], "docket": r["docket"]}
            for r in rows if is_bank_row(r) and re.search(r"terminat", r["category"] + " " + r["type"], re.I)
            and not re.search(r"insurance|section 19", r["type"], re.I)]


# ---- Browser side (runs on the GitHub runner) ------------------------------

def open_browser():
    """Return (playwright, browser) or raise ImportError if Playwright isn't installed."""
    from playwright.sync_api import sync_playwright  # noqa: PLC0415
    pw = sync_playwright().start()
    return pw, pw.chromium.launch()


def read_list(browser, url: str, want_pdfs: bool = True) -> list[dict] | None:
    """Rows on one release page; [] if the page loads but lists nothing; None if it didn't load."""
    page = browser.new_page()
    try:
        page.goto(url, wait_until="domcontentloaded", timeout=60000)
        try:
            page.wait_for_selector("text=/contains the following/i", timeout=30000)
        except Exception:
            return None
        page.wait_for_timeout(2500)
        rows = []
        for r in page.locator("[role=row], tr").all():
            parsed = parse_row(r.inner_text())
            if not parsed or any(p["docket"] == parsed["docket"] for p in rows):
                continue
            parsed["links"] = [h for h in (a.get_attribute("href") for a in r.locator("a").all()) if h]
            rows.append(parsed)
        if want_pdfs:
            for row in rows:
                if is_bank_row(row) and not re.search(r"terminat", row["category"], re.I):
                    row["pdf"] = find_pdf(browser, row.get("links", []))
        return rows
    finally:
        page.close()


def find_pdf(browser, links: list[str]) -> str:
    """Follow a row's record link to the order's download link, if there is one."""
    for href in links:
        if "document/download" in href:
            return href if href.startswith("http") else "https://orders.fdic.gov" + href
    for href in links[:2]:
        url = href if href.startswith("http") else "https://orders.fdic.gov" + href
        page = browser.new_page()
        try:
            page.goto(url, wait_until="domcontentloaded", timeout=45000)
            page.wait_for_timeout(4000)
            for a in page.locator("a").all():
                h = a.get_attribute("href") or ""
                if "document/download" in h or h.lower().endswith(".pdf"):
                    return h if h.startswith("http") else "https://orders.fdic.gov" + h
        except Exception:
            continue
        finally:
            page.close()
    return ""


class PdfReader:
    """Downloads order PDFs from inside a browser page on orders.fdic.gov.

    The site serves an incomplete certificate chain. Chromium completes it itself (as any
    browser does), but Playwright's separate HTTP client doesn't, so the download runs as a
    same-origin fetch() in the page, with normal certificate checks.
    """
    FETCH = """async (u) => {
        const r = await fetch(u, {credentials: 'include'});
        if (!r.ok) return 'HTTP ' + r.status;
        const b = new Uint8Array(await r.arrayBuffer());
        let s = ''; for (let i = 0; i < b.length; i += 0x8000) s += String.fromCharCode(...b.subarray(i, i + 0x8000));
        return 'B64:' + btoa(s);
    }"""

    def __init__(self, browser):
        self.page = browser.new_page()
        self.page.goto("https://orders.fdic.gov/s/", wait_until="domcontentloaded", timeout=60000)
        self.page.wait_for_timeout(3000)

    def text(self, url: str, max_pages: int = 40) -> str:
        import base64
        import io
        from pypdf import PdfReader as Reader  # noqa: PLC0415
        out = self.page.evaluate(self.FETCH, url)
        if not out.startswith("B64:"):
            raise OSError(out[:60])
        body = base64.b64decode(out[4:])
        if not body.startswith(b"%PDF"):
            raise OSError("not a PDF")
        reader = Reader(io.BytesIO(body))
        return " ".join((pg.extract_text() or "") for pg in reader.pages[:max_pages])

    def close(self):
        self.page.close()


def load_fdic(cache: dict, today: date, browser=None) -> tuple[list[dict], list[dict], str]:
    """cache: {"YYYY-MM": {"url": ..., "rows": [...]}} for release months already found.
    Returns (actions, terminations, status)."""
    checked = found = 0
    if browser is not None:
        for y, m in release_months(today):
            key = f"{y}-{m:02d}"
            if key in cache:
                continue
            for d in candidate_dates(y, m, today)[:6]:
                url = LIST_URL.format(y=y, m=m, d=d.day)
                checked += 1
                rows = read_list(browser, url)
                if rows:
                    cache[key] = {"url": url, "released": d.isoformat(), "rows": rows}
                    found += 1
                    break
    actions, ended = [], []
    for v in cache.values():
        actions += [a for a in (to_action(r, v["url"]) for r in v["rows"]) if a]
        ended += terminations(v["rows"])
    mode = "browser" if browser is not None else "no browser this run; cache only"
    return actions, ended, (f"ok ({mode}), {len(cache)} monthly lists known ({found} new, {checked} pages checked), "
                            f"{len(actions)} bank orders, {len(ended)} terminations")
