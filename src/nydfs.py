"""Collect New York DFS enforcement actions against banks, money transmitters and crypto firms.

NYDFS lists every action for banking and licensed financial services on one page:

    https://www.dfs.ny.gov/industry_guidance/enforcement_actions_lfs

as a table: Action Date (YYYY-MM-DD) | Action (linked to a page about the order) | Category.
When NYDFS finds an order's obligations met, it adds a "Satisfaction Date" to the row,
so an order with no satisfaction date is still in force.

We keep the categories a fraud/AML buyer sits in (banks and trusts, money transmitters,
virtual currency, banking and financial services) and skip insurance, mortgage servicing,
debt collection, student lending and the like. Each kept order's page is read to tag its
theme (BSA/AML, sanctions, cybersecurity and so on).
"""
from __future__ import annotations

import html as html_lib
import re
from datetime import date, datetime
from urllib.parse import urljoin

URLS = ["https://www.dfs.ny.gov/industry_guidance/enforcement_actions_lfs",
        "https://www.dfs.ny.gov/industry-guidance/enforcement-actions-lfs"]
ROW = re.compile(r"<tr[^>]*>(.*?)</tr>", re.I | re.S)
LINK = re.compile(r'<a[^>]+href="([^"]+)"[^>]*>(.*?)</a>', re.I | re.S)
ISO = re.compile(r"\b(20\d{2}-\d{2}-\d{2})\b")
SATISFIED = re.compile(r"satisf\w*\s+date:?\s*(20\d{2}-\d{2}-\d{2})", re.I)

KEEP = re.compile(r"banks and trusts|banking and financial services|money transmitter|virtual currency", re.I)
SKIP_NAME = re.compile(r"mortgage|mr\. cooper|insurance|attorneys at law|student|debt", re.I)
CRYPTO = re.compile(r"virtual currency|crypto|bitcoin|coin|paxos|gemini|binance|bitstamp|bittrex|robinhood crypto|"
                    r"ripple|circle|kraken|blockchain|digital asset", re.I)
FINTECH = re.compile(r"money transmitter|block, inc|paypal|wise|sigue|remitly|western union|moneygram|venmo|"
                     r"cash app|stripe|payoneer|order express|intermex|ria financial", re.I)
FOREIGN = re.compile(r"\b(AB|Abp|AG|ASA|S\.A\.|SpA|plc|Limited)\b|Banken|Swedbank|Nordea|Bank of Pakistan|"
                     r"Habib|Deutsche|Credit Suisse|Societe|Mashreq|Danske", re.I)
OPEN_YEARS = 2      # NYDFS publishes satisfaction dates, so orders newer than this with none are treated as open
MIN_HITS = 5        # NYDFS orders run thousands of words; a theme needs repeated mentions, not a passing one
CYBER = re.compile(r"cybersecurity|23 NYCRR\s*(?:part\s*)?500|ransomware|multi-factor", re.I)
AML = re.compile(r"\b(?:bsa|aml|anti-money laundering|money laundering|bank secrecy|suspicious activity|ofac|sanctions?)\b", re.I)


def text_of(s: str) -> str:
    return re.sub(r"\s+", " ", html_lib.unescape(re.sub(r"<[^>]+>", " ", s))).strip()


def respondent(title: str) -> str:
    """'Department of Financial Services Issues Consent Order to Block, Inc.' -> 'Block, Inc.'"""
    t = re.sub(r"(?i)satisf\w*\s+date:?.*$", "", title).strip()
    m = re.search(r"(?i)\b(?:order|agreement|penalty|settlement)\s+(?:to|with|against)\s+(.+)$", t)
    return (m.group(1) if m else t).strip()


def segment_of(name: str, category: str) -> str | None:
    if CRYPTO.search(name) or re.search(r"virtual currency", category, re.I):
        return "Crypto"
    if FINTECH.search(name) or re.search(r"money transmitter", category, re.I):
        return "Fintech / payments"
    if FOREIGN.search(name):
        return "Foreign bank (NY branch)"
    return None     # let the main scorer decide (megabank, community bank and so on)


def parse(html: str, base: str = URLS[0], today: date | None = None) -> list[dict]:
    today = today or date.today()
    out = []
    for row in ROW.findall(html):
        cells = re.findall(r"<t[dh][^>]*>(.*?)</t[dh]>", row, re.I | re.S)
        if len(cells) < 3:
            continue
        d = ISO.search(text_of(cells[0]))
        link = LINK.search(cells[1])
        if not d or not link:
            continue
        category = text_of(cells[2])
        title = text_of(link.group(2))
        name = respondent(title)
        if not KEEP.search(category) or SKIP_NAME.search(name):
            continue
        acted = datetime.strptime(d.group(1), "%Y-%m-%d").date()
        sat = SATISFIED.search(text_of(cells[1]))
        item = {
            "institution": name,
            "regulator": "NYDFS",
            "action": "Consent order" if re.search(r"consent order", title, re.I) else title[:80],
            "date": acted.isoformat(),
            "summary": "",
            "category": category,
            "url": urljoin(base, html_lib.unescape(link.group(1))),
            "source": "NYDFS enforcement actions (automated)",
        }
        if sat:
            item["terminated"] = sat.group(1)
        elif (today - acted).days <= OPEN_YEARS * 365:
            item["active_order"] = True
        seg = segment_of(name, category)
        if seg:
            item["segment"] = seg
        out.append(item)
    return out


def load_nydfs(fetch, render=None, today: date | None = None) -> tuple[list[dict], str]:
    """fetch(url) -> html; render(url) -> html from a real browser, for when plain fetching is blocked."""
    errors = []
    for getter, how in ((fetch, "fetch"), (render, "browser")):
        if getter is None:
            continue
        for url in URLS:
            try:
                html = getter(url)
            except Exception as exc:
                errors.append(f"{how}: {exc.__class__.__name__}")
                continue
            items = parse(html, url, today)
            if items:
                live = sum(1 for i in items if not i.get("terminated"))
                return items, f"ok via {how}, {len(items)} bank, money-transmitter and crypto actions ({live} not yet satisfied)"
            errors.append(f"{how}: no rows found")
    return [], "unavailable this run (" + "; ".join(errors[-3:]) + ")"


def tag(items: list[dict], cache: dict, get, get_pdf=None) -> str:
    """Read each order's page, and the order PDF it links to, once (cached by URL) to tag its theme."""
    import collect  # noqa: PLC0415  (avoids a circular import at module load)
    read = failed = 0
    for it in items:
        url = it["url"]
        stale = url in cache and not cache[url].get("pdf_checked")
        if (url not in cache or stale) and get and not it.get("terminated"):
            try:
                page = get(url)
                if page.lstrip().startswith("%PDF"):
                    # Many NYDFS order links go straight to the order PDF; read it as a PDF.
                    page, pdfs = "", [url]
                else:
                    pdfs = [p for p in collect.pdf_links(page, url) if "/system/files/" in p][:2]
                text = text_of(page)
                for link in pdfs:
                    try:
                        text += " " + (get_pdf or collect.pdf_text)(link)
                    except Exception:
                        continue
                if len(CYBER.findall(text)) > 2 * len(AML.findall(text)):
                    themes = ["Cybersecurity"]     # a cyber order isn't a fraud/AML buying signal; scores no theme points
                else:
                    themes = [t for t in collect.classify_text(text, MIN_HITS) if t != "Safety & soundness"]
                cache[url] = {"themes": themes or ["Unclassified"], "pdf_checked": True, "pdfs": len(pdfs)}
                read += 1
            except Exception:
                failed += 1
        if url in cache:
            it["themes"] = cache[url]["themes"]
            it["summary"] = f"NYDFS {it['category'].lower()} action; tagged automatically from the order."
    return f"read {read} new orders, {failed} unreadable, {len(cache)} cached"
