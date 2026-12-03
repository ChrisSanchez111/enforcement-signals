import sys
import unittest
from datetime import date
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))
import collect  # noqa: E402
import fdic  # noqa: E402
import fincen  # noqa: E402

# Row text the way the browser returns it from orders.fdic.gov (cells split by tabs).
REGENT = "Regent Bank\tRegent Bank\tTULSA\tOK\tStipulated Orders and Written Agreements\tCease and Desist / Consent Orders\t10/27/2026\tFDIC-26-0072b"
CROSS_RIVER = "Cross River Bank\tCross River Bank\tFORT LEE\tNJ\tTermination of Action\tCease and Desist / Consent Orders\t10/30/2026\tFDIC-22-0040b"
PERSON = "Simon A. Adagwuni\tBarclays Bank Delaware\tWILMINGTON\tDE\tStipulated Orders and Written Agreements\tRemoval/Prohibition Order\t10/15/2026\tFDIC-26-0045e"
HEADER = "Respondent\tBank Name\tCity\tSt\tCategory\tType\tIssued\tDocket No."

FINCEN_HTML = """
<table><tr><th>Enforcement Action</th><th>Date</th><th>Matter Number</th><th>Financial Institution</th></tr>
<tr><td><a href="/system/files/2026-10/BoA-Consent-Order-Execution-Final.pdf">In the Matter of Bank of America, N.A.</a></td>
<td>10/13/2026</td><td>2026-03</td><td>Depository Institutions</td></tr>
<tr><td><a href="/system/files/2026-07/UBS-Consent-Order.pdf">In the Matter of UBS Financial Services Inc.</a></td>
<td>08/03/2026</td><td>2026-02</td><td>Securities and Futures</td></tr>
<tr><td><a href="/system/files/2025-12/PaxfulConsentOrder.pdf">Paxful, Inc. and Paxful USA, Inc.</a></td>
<td>12/09/2025</td><td>2025-02</td><td>Money Services Businesses</td></tr>
<tr><td><a href="/system/files/enforcement_action/2024-01-31/x.pdf">In the Matter of Gyanendra Kumar Asre</a></td>
<td>01/31/2024</td><td>2024-01</td><td>Depository Institutions, Money Services Businesses</td></tr>
</table>"""


class FdicTests(unittest.TestCase):
    def test_parse_row(self):
        r = fdic.parse_row(REGENT)
        self.assertEqual((r["bank"], r["city"], r["state"], r["issued"], r["docket"]),
                         ("Regent Bank", "TULSA", "OK", "10/27/2026", "FDIC-26-0072b"))
        self.assertEqual(r["type"], "Cease and Desist / Consent Orders")

    def test_newline_separated_cells(self):
        self.assertEqual(fdic.parse_row(REGENT.replace("\t", "\n"))["docket"], "FDIC-26-0072b")

    def test_header_is_skipped(self):
        self.assertIsNone(fdic.parse_row(HEADER))

    def test_consent_order_becomes_action(self):
        a = fdic.to_action(fdic.parse_row(REGENT), "https://orders.fdic.gov/x")
        self.assertEqual(a["institution"], "Regent Bank (Tulsa, OK)")
        self.assertEqual((a["regulator"], a["action"], a["date"]), ("FDIC", "Consent order", "2026-10-27"))

    def test_individuals_and_terminations_are_not_actions(self):
        self.assertIsNone(fdic.to_action(fdic.parse_row(PERSON), "u"))
        self.assertIsNone(fdic.to_action(fdic.parse_row(CROSS_RIVER), "u"))

    def test_terminations(self):
        rows = [fdic.parse_row(t) for t in (REGENT, CROSS_RIVER, PERSON)]
        self.assertEqual([t["institution"] for t in fdic.terminations(rows)], ["Cross River Bank (Fort Lee, NJ)"])

    def test_candidate_dates_prefer_last_friday(self):
        self.assertEqual(fdic.candidate_dates(2026, 11, date(2026, 12, 3))[0], date(2026, 11, 27))
        self.assertTrue(all(d <= date(2026, 12, 3) for d in fdic.candidate_dates(2026, 12, date(2026, 12, 3))))

    def test_load_from_cache_without_browser(self):
        cache = {"2026-11": {"url": "u", "rows": [fdic.parse_row(REGENT), fdic.parse_row(CROSS_RIVER)]}}
        actions, ended, status = fdic.load_fdic(cache, date(2026, 12, 3), browser=None)
        self.assertEqual(len(actions), 1)
        self.assertEqual(len(ended), 1)
        self.assertIn("cache only", status)

    def test_termination_removes_curated_order(self):
        curated = [{"institution": "Cross River Bank (Fort Lee, NJ)", "regulator": "FDIC", "date": "2023-03-01"}]
        ended = [{"institution": "Cross River Bank (Fort Lee, NJ)", "regulator": "FDIC", "date": "10/30/2026"}]
        self.assertEqual(collect.apply_terminations(curated, ended), 1)
        self.assertEqual(curated[0]["terminated"], "10/30/2026")


class FincenTests(unittest.TestCase):
    def test_parse_keeps_banks_and_money_services(self):
        items = fincen.parse(FINCEN_HTML, "https://www.fincen.gov/news/enforcement-actions/")
        self.assertEqual([i["institution"] for i in items], ["Bank of America, N.A.", "Paxful, Inc. and Paxful USA, Inc."])
        boa, pax = items
        self.assertEqual((boa["date"], boa["themes"]), ("2026-10-13", ["BSA/AML"]))
        self.assertEqual(boa["url"], "https://www.fincen.gov/system/files/2026-10/BoA-Consent-Order-Execution-Final.pdf")
        self.assertEqual(pax["segment"], "Crypto")

    def test_falls_back_to_browser(self):
        def blocked(url):
            raise OSError("403")
        items, status = fincen.load_fincen(blocked, render=lambda u: FINCEN_HTML)
        self.assertEqual(len(items), 2)
        self.assertIn("browser", status)

    def test_scores_as_bsa(self):
        item = collect.enrich(fincen.parse(FINCEN_HTML)[1], date(2026, 12, 3))
        self.assertIn("Transaction Monitoring", item["solutions"])


if __name__ == "__main__":
    unittest.main()
