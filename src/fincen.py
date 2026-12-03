"""Collect FinCEN enforcement actions from https://www.fincen.gov/news/enforcement-actions/

The page is a table: Enforcement Action (linked to the order PDF) | Date | Matter Number |
Financial Institution (a category such as "Depository Institutions" or "Money Services Businesses").

Rather than depend on the exact table markup, we find each link to an order PDF and read
the date, matter number and category from the text that follows it, up to the next order.
Every FinCEN action is a Bank Secrecy Act case, so the theme is always BSA/AML.
"""
from __future__ import annotations

import html as html_lib
import re
from datetime import datetime
from urllib.parse import urljoin

URLS = ["https://www.fincen.gov/news/enforcement-actions/", "https://www.fincen.gov/news-room/enforcement-actions"]
ORDER_LINK = re.compile(r'<a[^>]+href="([^"]*/system/files/[^"]+\.pdf)"[^>]*>(.*?)</a>', re.I | re.S)
DATE = re.compile(r"\b(\d{2}/\d{2}/\d{4})\b")
MATTER = re.compile(r"\b(20\d{2}-\d{2})\b")
# Categories worth keeping, and the segment each maps to.
KEEP = {"depository institutions": None, "money services businesses": "Fintech / payments"}
CRYPTO = re.compile(r"crypto|bitcoin|virtual|digital asset|exchange|paxful|binance|coin", re.I)
COMPANY = re.compile(r"\b(bank|n\.a\.|inc|llc|ltd|corp|company|co\.|services|trust|lp|plc|group|financial)\b", re.I)


def text_of(s: str) -> str:
    return re.sub(r"\s+", " ", html_lib.unescape(re.sub(r"<[^>]+>", " ", s))).strip()


def parse(html: str, base: str = URLS[0]) -> list[dict]:
    links = list(ORDER_LINK.finditer(html))
    out = []
    for i, m in enumerate(links):
        tail = html[m.end(): links[i + 1].start() if i + 1 < len(links) else m.end() + 3000]
        tail_text = text_of(tail)
        d = DATE.search(tail_text)
        if not d:
            continue
        name = re.sub(r"^in the matter of\s+", "", text_of(m.group(2)), flags=re.I).strip(" ")
        cats = [c for c in KEEP if c in tail_text.lower()[:400]]
        if not cats or not COMPANY.search(name):
            continue   # casinos, broker-dealers, individuals: not this tracker's buyer
        seg = "Crypto" if CRYPTO.search(name) else KEEP[cats[0]]
        matter = MATTER.search(tail_text)
        item = {
            "institution": name,
            "regulator": "FinCEN",
            "action": "Consent order (civil money penalty)",
            "date": datetime.strptime(d.group(1), "%m/%d/%Y").date().isoformat(),
            "summary": f"FinCEN Bank Secrecy Act enforcement action{', matter ' + matter.group(1) if matter else ''}.",
            "themes": ["BSA/AML"],
            "url": urljoin(base, m.group(1)),
            "source": "FinCEN enforcement actions (automated)",
        }
        if seg:
            item["segment"] = seg
        out.append(item)
    return out


def load_fincen(fetch, render=None) -> tuple[list[dict], str]:
    """fetch(url) -> html; render(url) -> html from a real browser, used if plain fetching is blocked."""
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
            items = parse(html, url)
            if items or ORDER_LINK.search(html):
                return items, f"ok via {how}, {len(items)} bank and money-services actions"
            errors.append(f"{how}: no order links found")
    return [], "unavailable this run (" + "; ".join(errors[-3:]) + ")"
