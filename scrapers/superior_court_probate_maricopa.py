"""Maricopa County AZ -- Superior Court probate cases (see superior_court_cases_maricopa.py). Built 2027-01-01."""

from __future__ import annotations

import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from scrapers.superior_court_cases_maricopa import run_scraper as _run  # noqa: E402


def run_scraper(out_dir: Path, **kw) -> dict:
    return _run(out_dir, "probate", **kw)
