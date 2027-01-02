"""Offline tests for the Maricopa court year-boundary walk."""
import sys
import tempfile
import unittest
from datetime import date, datetime
from pathlib import Path
from unittest import mock

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO))

from scrapers import superior_court_cases_maricopa as sc  # noqa: E402


def fake(sess, throttle, kind, number):
    year = int(number[2:6])
    n = int(number[7:])
    prefix = "PB" if kind == "probate" else "CV"
    assert number.startswith(prefix)
    data = {}
    if year == 2026 and n <= 60:
        d = date(2026, 12, 1 + (n - 1) // 2)
        return {"parties": [], "file_date": d.isoformat(), "earliest_docket_date": d.isoformat(), "case_type": kind}
    if year == 2027 and kind == "civil" and n <= 3:
        return {"parties": [], "file_date": "2027-01-02", "earliest_docket_date": "2027-01-02", "case_type": kind}
    return None


class YearBoundaryTest(unittest.TestCase):
    def run_kind(self, kind, today, **kw):
        # The retained scraper is tested with the flag patched on, using mocked court responses only.
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(sc, "fetch_case", side_effect=fake), \
                mock.patch.object(sc, "superior_court_enabled", return_value=True):
            return sc.run_scraper(Path(tmp), kind, days_back=7, today=today, verbose=False, **kw)

    def test_cross_year_window_includes_previous_year(self):
        st = self.run_kind("probate", date(2027, 1, 1))
        self.assertEqual(st["errors"], [])
        # 2026 case n is filed Dec 1 + (n-1)//2; Dec 25 starts at n=49 -> 12 cases
        self.assertEqual(st["records_pulled"], 12)
        self.assertIn("2026", st["per_year"])

    def test_explicit_start_applies_to_previous_year(self):
        st = self.run_kind("civil", date(2027, 1, 2), start_number=45)
        self.assertEqual(st["errors"], [])
        # cutoff Dec 26 -> starts n=51 -> 10 cases, plus 3 in 2027
        self.assertEqual(st["records_pulled"], 13)

    def test_current_year_only(self):
        st = self.run_kind("civil", date(2027, 1, 8))
        self.assertEqual(st["errors"], [])
        self.assertEqual(list(st["per_year"]), ["2027"])
        self.assertEqual(st["records_pulled"], 3)


if __name__ == "__main__":
    unittest.main()
