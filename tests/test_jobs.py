import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))
import jobs  # noqa: E402


class TestJobs(unittest.TestCase):
    def test_clean_name(self):
        self.assertEqual(jobs.clean_name("Evolve Bank & Trust (West Memphis, AR)"), "Evolve Bank & Trust")
        self.assertEqual(jobs.clean_name("United Texas Bank, N.A. (Dallas, TX)"), "United Texas Bank")
        self.assertEqual(jobs.clean_name("Circle (USDC)"), "Circle")

    def test_slug_candidates(self):
        s = jobs.slug_candidates("Evolve Bank & Trust (West Memphis, AR)")
        self.assertIn("evolvebankandtrust", s)
        self.assertIn("evolve", s)
        self.assertEqual(jobs.slug_candidates("Crypto.com")[0], "cryptocom")

    def test_parse_greenhouse(self):
        payload = {"jobs": [{"title": "BSA/AML Officer", "absolute_url": "https://x/1",
                             "location": {"name": "Remote"}, "content": "&lt;p&gt;Lead consent order remediation&lt;/p&gt;"}]}
        j = jobs.parse_board("greenhouse", payload)
        self.assertEqual(j[0]["text"], "Lead consent order remediation")

    def test_parse_lever_and_ashby(self):
        lever = [{"text": "Fraud Analyst", "hostedUrl": "https://l/1", "categories": {"location": "NYC"},
                  "descriptionPlain": "Review alerts", "lists": [{"content": "<li>Support the lookback</li>"}]}]
        self.assertIn("lookback", jobs.parse_board("lever", lever)[0]["text"])
        ashby = {"jobs": [{"title": "KYC Lead", "jobUrl": "https://a/1", "location": "SF",
                           "descriptionPlain": "Partner bank oversight", "isListed": True},
                          {"title": "Hidden", "isListed": False}]}
        self.assertEqual(len(jobs.parse_board("ashby", ashby)), 1)

    def test_classify(self):
        self.assertIsNone(jobs.classify({"title": "Software Engineer", "url": "", "location": "", "text": "consent order"}))
        c = jobs.classify({"title": "AML Investigator", "url": "", "location": "",
                           "text": "Help close MRAs and support our sponsor bank exam"})
        self.assertIn("MRA", c["signals"])
        self.assertIn("sponsor/partner bank", c["signals"])
        self.assertEqual(jobs.classify({"title": "Fraud Ops Analyst", "url": "", "location": "", "text": "queues"})["signals"], [])

    def test_summarize_levels(self):
        base = {"url": "", "location": ""}
        gh = {"ats": "greenhouse", "slug": "x"}
        rem = [dict(base, title="BSA Manager", text="consent order remediation program")]
        self.assertEqual(jobs.summarize("X", gh, rem)["level"], "remediation")
        build = [dict(base, title=f"Fraud Analyst {i}", text="") for i in range(3)]
        self.assertEqual(jobs.summarize("X", {"ats": "lever", "slug": "x"}, build)["level"], "build-out")
        none = [dict(base, title="Designer", text="")]
        self.assertEqual(jobs.summarize("X", {"ats": "ashby", "slug": "x"}, none)["level"], "none")

    def test_weak_phrases_alone_are_not_remediation(self):
        base = {"url": "", "location": ""}
        weak = [dict(base, title="Compliance Analyst", text="Work with our partner bank and examiners")]
        self.assertEqual(jobs.summarize("X", {"ats": "greenhouse", "slug": "x"}, weak)["level"], "hiring")
        lone = [dict(base, title="Compliance Manager", text="Own issue remediation")]
        self.assertEqual(jobs.summarize("X", {"ats": "greenhouse", "slug": "x"}, lone)["level"], "hiring")
        paired = [dict(base, title="Compliance Manager", text="Lead remediation with our sponsor bank")]
        self.assertEqual(jobs.summarize("X", {"ats": "greenhouse", "slug": "x"}, paired)["level"], "remediation")

    def test_excluded_titles(self):
        for t in ("Account Executive - Fraud", "Security Compliance Lead", "Senior GRC Analyst",
                  "Technical Compliance Analyst"):
            self.assertIsNone(jobs.classify({"title": t, "url": "", "location": "", "text": "consent order"}), t)
        self.assertIsNotNone(jobs.classify({"title": "Fraud Strategy Lead", "url": "", "location": "", "text": ""}))

    def test_suspect_guessed_board(self):
        few = [{"title": "Designer", "url": "", "location": "", "text": ""}]
        self.assertTrue(jobs.summarize("X", {"ats": "ashby", "slug": "x"}, few, "guessed")["suspect_match"])
        self.assertNotIn("suspect_match", jobs.summarize("X", {"ats": "ashby", "slug": "x"}, few, "pinned"))

    def test_parse_smartrecruiters_workable_workday(self):
        sr = {"content": [{"id": "123", "name": "AML Investigator", "ref": "https://api/123",
                           "location": {"city": "Austin", "country": "us"}, "company": {"identifier": "Wise"}}]}
        j = jobs.parse_board("smartrecruiters", sr)[0]
        self.assertEqual(j["url"], "https://jobs.smartrecruiters.com/Wise/123")
        self.assertEqual(j["detail"], "https://api/123")
        detail = {"jobAd": {"sections": {"jobDescription": {"text": "<p>Support the lookback</p>"}}}}
        self.assertIn("lookback", jobs.detail_text("smartrecruiters", detail))
        wk = {"jobs": [{"title": "KYC Analyst", "url": "https://w/1", "city": "NYC", "country": "US",
                        "description": "<p>MRA closure</p>"}]}
        self.assertEqual(jobs.parse_board("workable", wk)[0]["text"], "MRA closure")
        wd = {"jobPostings": [{"title": "BSA Officer", "externalPath": "/job/NY/BSA-Officer_R1", "locationsText": "New York"}]}
        self.assertEqual(jobs.parse_board("workday", wd)[0]["path"], "/job/NY/BSA-Officer_R1")

    def test_pinned_failure_does_not_guess(self):
        calls = []
        orig = jobs.fetch_board
        jobs.fetch_board = lambda b: calls.append(b) or []
        try:
            self.assertIsNone(jobs.find_board("Wise", {"ats": "smartrecruiters", "slug": "Wise"}))
            self.assertEqual(len(calls), 1)
        finally:
            jobs.fetch_board = orig

    def test_guess_picks_biggest_board(self):
        orig = jobs.fetch_board
        sizes = {("greenhouse", "ramp"): 1, ("ashby", "ramp"): 120}
        jobs.fetch_board = lambda b: [{}] * sizes.get((b["ats"], b["slug"]), 0)
        try:
            b, j, m = jobs.find_board("Ramp")
            self.assertEqual((b["ats"], len(j), m), ("ashby", 120, "guessed"))
        finally:
            jobs.fetch_board = orig


if __name__ == "__main__":
    unittest.main()
