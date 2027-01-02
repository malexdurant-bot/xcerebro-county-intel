"""Offline tests: Superior Court probate and civil are disabled by default."""
import contextlib
import importlib.util
import io
import json
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO))

from scrapers import superior_court_cases_maricopa as sc
from scrapers import superior_court_civil_maricopa, superior_court_probate_maricopa


class SuperiorCourtDisabledTest(unittest.TestCase):
    def setUp(self):
        self.cfg = json.loads((REPO / "config/counties/maricopa_az.json").read_text())

    def test_config_disables_both_and_keeps_recorder(self):
        for kind in ("probate", "civil"):
            s = self.cfg["sources"][f"maricopa_superior_court_{kind}"]
            self.assertIs(s["enabled"], False)
            self.assertIs(s["allowed_to_export"], False)
            self.assertIn("robots.txt", s["paused_reason"])
            self.assertFalse(sc.superior_court_enabled(kind))
            self.assertFalse(sc.superior_court_enabled(kind, {"sources": {}}))
            self.assertFalse(sc.superior_court_enabled(
                kind, {"sources": {f"maricopa_superior_court_{kind}": {"enabled": "true"}}}))
            self.assertTrue(sc.superior_court_enabled(
                kind, {"sources": {f"maricopa_superior_court_{kind}": {"enabled": True}}}))
        self.assertIs(self.cfg["sources"]["maricopa_recorder_recordings"]["enabled"], True)

    def test_direct_scrapers_refuse_without_requests(self):
        with tempfile.TemporaryDirectory() as tmp,                 mock.patch.object(sc, "session", side_effect=AssertionError("network")) as sess:
            for mod in (superior_court_probate_maricopa, superior_court_civil_maricopa):
                with self.assertRaisesRegex(RuntimeError, "disabled"):
                    mod.run_scraper(Path(tmp))
            sess.assert_not_called()

    def test_pipeline_never_scrapes_disabled_sources(self):
        spec = importlib.util.spec_from_file_location("maricopa_pipeline_test", REPO / "runs/maricopa_az/run_pipeline.py")
        pipeline = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(pipeline)
        stats = lambda *a, **kw: {"records_pulled": 0, "new_record_count": 0, "errors": []}
        for args in (["--dry-run"], ["--courts-only", "--dry-run"], ["--skip-scrape", "--dry-run"]):
            with self.subTest(args=args), tempfile.TemporaryDirectory() as tmp, contextlib.ExitStack() as stack:
                root = Path(tmp)
                (root / "config/counties").mkdir(parents=True)
                shutil.copy(REPO / "config/counties/maricopa_az.json", root / "config/counties/maricopa_az.json")
                stack.enter_context(mock.patch.object(pipeline, "ROOT", root))
                stack.enter_context(mock.patch.object(sys, "argv", ["run_pipeline.py", "--smoke", *args]))
                stack.enter_context(contextlib.redirect_stdout(io.StringIO()))
                for name in ("recorder_maricopa", "treasurer_tax_lien_maricopa", "justice_court_evictions_maricopa"):
                    stack.enter_context(mock.patch(f"scrapers.{name}.run_scraper", side_effect=stats))
                blocked = [stack.enter_context(mock.patch(f"scrapers.{name}.run_scraper"))
                           for name in ("superior_court_probate_maricopa", "superior_court_civil_maricopa")]
                pipeline.main()
                for m in blocked:
                    m.assert_not_called()


if __name__ == "__main__":
    unittest.main()
