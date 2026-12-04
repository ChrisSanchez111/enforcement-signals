import sys
import unittest
from datetime import date
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))
import collect  # noqa: E402
import nydfs  # noqa: E402

PAGE = """<table><thead><tr><th>Action Date</th><th>Action</th><th>Category</th></tr></thead><tbody>
<tr><td>2026-11-19</td><td><a href="/industry-guidance/enforcement-discipline/ea20261119-order-rocket-mortgage">Department of Financial Services Issues Consent Order to Rocket Mortgage, LLC</a></td><td>Banks and Trusts</td></tr>
<tr><td>2026-10-15</td><td><a href="/industry-guidance/enforcement-discipline/ea20261015-seb">Department of Financial Services Issues Consent Order to Skandinaviska Enskilda Banken AB</a></td><td>Banks and Trusts</td></tr>
<tr><td>2026-08-03</td><td><a href="/industry-guidance/enforcement-discipline/ea20260803-order-express-inc">Department of Financial Services Issues Consent Order to Order Express, Inc.</a></td><td>Money Transmitters</td></tr>
<tr><td>2025-08-07</td><td><a href="/industry-guidance/enforcement-discipline/ea20250807-co-paxos-trust-company">Department of Financial Services Issues Consent Order to Paxos Trust Company, LLC</a></td><td>Banks and Trusts</td></tr>
<tr><td>2025-04-10</td><td><a href="/industry-guidance/enforcement-discipline/ea20250410-block">Department of Financial Services Issues Consent Order to Block, Inc.</a></td><td>Banks and Trusts</td></tr>
<tr><td>2022-10-05</td><td><a href="/x/rhinebeck">Department of Financial Services Issues Consent Order to Rhinebeck Bank</a><br>Satisfaction Date: 2026-04-22</td><td>Banks and Trusts</td></tr>
<tr><td>2023-06-12</td><td><a href="/x/geico">Department of Financial Services Issues Consent Order to GEICO</a></td><td>Insurance</td></tr>
<tr><td>2018-01-01</td><td><a href="/x/old.pdf">Department of Financial Services Issues Consent Order to Old Bank</a></td><td>Banks and Trusts</td></tr>
</tbody></table>"""


class NydfsTests(unittest.TestCase):
    def setUp(self):
        self.items = nydfs.parse(PAGE, nydfs.URLS[0], date(2026, 12, 3))
        self.by = {i["institution"]: i for i in self.items}

    def test_keeps_financial_categories_and_skips_others(self):
        self.assertNotIn("Rocket Mortgage, LLC", self.by)      # mortgage servicer
        self.assertNotIn("GEICO", self.by)                    # insurance
        self.assertIn("Block, Inc.", self.by)

    def test_segments(self):
        self.assertEqual(self.by["Paxos Trust Company, LLC"]["segment"], "Crypto")
        self.assertEqual(self.by["Block, Inc."]["segment"], "Fintech / payments")
        self.assertEqual(self.by["Order Express, Inc."]["segment"], "Fintech / payments")
        self.assertEqual(self.by["Skandinaviska Enskilda Banken AB"]["segment"], "Foreign bank (NY branch)")

    def test_open_and_satisfied_orders(self):
        self.assertTrue(self.by["Block, Inc."]["active_order"])
        self.assertEqual(self.by["Rhinebeck Bank"]["terminated"], "2026-04-22")
        self.assertNotIn("active_order", self.by["Old Bank"])   # too old to assume it's still open
        self.assertTrue(self.by["Paxos Trust Company, LLC"]["active_order"])

    def test_absolute_url(self):
        self.assertEqual(self.by["Block, Inc."]["url"],
                         "https://www.dfs.ny.gov/industry-guidance/enforcement-discipline/ea20250410-block")

    def test_tagging_reads_order_page(self):
        page = "<p>Block failed to maintain an effective BSA/AML program and anti-money laundering controls.</p>" * 3
        items = [dict(self.by["Block, Inc."])]
        nydfs.tag(items, {}, lambda u: page)
        self.assertEqual(items[0]["themes"], ["BSA/AML"])
        scored = collect.enrich(items[0], date(2026, 12, 3))
        self.assertTrue(scored["icp"])
        self.assertIn("Transaction Monitoring", scored["solutions"])

    def test_tagging_follows_order_pdf(self):
        page = '<p>Consent order.</p><a href="/system/files/documents/2025/04/ea20250410-block.pdf">Order</a>'
        order = "The Bank Secrecy Act and anti-money laundering program had gaps in suspicious activity monitoring. " * 3
        seen = []
        items = [dict(self.by["Block, Inc."])]
        nydfs.tag(items, {}, lambda u: page, get_pdf=lambda u: seen.append(u) or order)
        self.assertEqual(seen, ["https://www.dfs.ny.gov/system/files/documents/2025/04/ea20250410-block.pdf"])
        self.assertEqual(items[0]["themes"], ["BSA/AML"])

    def test_link_that_is_itself_a_pdf(self):
        items = [dict(self.by["Paxos Trust Company, LLC"])]
        nydfs.tag(items, {}, lambda u: "%PDF-1.7 binary", get_pdf=lambda u: "anti-money laundering and BSA failures. " * 3)
        self.assertEqual(items[0]["themes"], ["BSA/AML"])

    def test_cyber_order_is_not_an_aml_signal(self):
        items = [dict(self.by["Order Express, Inc."])]
        text = "ransomware incident; cybersecurity program; 23 NYCRR Part 500; third-party service provider. " * 4
        nydfs.tag(items, {}, lambda u: text)
        self.assertEqual(items[0]["themes"], ["Cybersecurity"])

    def test_browser_fallback(self):
        def blocked(url):
            raise OSError("403")
        items, status = nydfs.load_nydfs(blocked, render=lambda u: PAGE, today=date(2026, 12, 3))
        self.assertTrue(items)
        self.assertIn("browser", status)


if __name__ == "__main__":
    unittest.main()
