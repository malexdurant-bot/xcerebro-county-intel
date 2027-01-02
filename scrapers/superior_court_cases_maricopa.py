"""
Maricopa County, AZ -- Superior Court probate and civil case details.
  Probate: https://www.superiorcourt.maricopa.gov/docket/ProbateCourtCases/caseInfo.asp?caseNumber=PB<year>-NNNNNN
  Civil:   https://www.superiorcourt.maricopa.gov/docket/CivilCourtCases/caseInfo.asp?caseNumber=CV<year>-NNNNNN
Built 2027-01-01.

The public search only searches by name / business / case number, so it cannot list
new filings by date. Case numbers are sequential within a year, so new cases are
found by walking case numbers forward (parsed cases are cached) and keeping
those whose filing date falls in the window. DISABLED by default: https://www.superiorcourt.maricopa.gov/robots.txt disallows '/Docket/',
including lowercase '/docket/'. The court also returned server-busy replies.
Code is retained; running requires sources.maricopa_superior_court_<kind>.enabled = true
in config/counties/maricopa_az.json. Probate signals still come from the Recorder.

Probate detail has no explicit file-date field: the earliest docket filing date is
used. Civil detail has "File Date".
Pacing >= 4 s between requests. Stops on any challenge page.
"""

from __future__ import annotations

import html as htmllib
import json
import re
import sys
from datetime import date, datetime, timedelta
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from scrapers._maricopa_common import SourceBlocked, Throttle, get, merge_write_jsonl, session, wrap  # noqa: E402

HOST = "https://www.superiorcourt.maricopa.gov/docket"
KINDS = {
    "probate": {"path": "ProbateCourtCases", "prefix": "PB", "source_id": "superior_court_probate_maricopa"},
    "civil": {"path": "CivilCourtCases", "prefix": "CV", "source_id": "superior_court_civil_maricopa"},
}

# Disabled by default, even if the config flag is missing.
# https://www.superiorcourt.maricopa.gov/robots.txt disallows /Docket/ (and therefore /docket/).
SUPERIOR_COURT_ENABLED_DEFAULT = False
COUNTY_CONFIG = REPO_ROOT / "config" / "counties" / "maricopa_az.json"


def superior_court_enabled(kind: str, config: dict | None = None) -> bool:
    if config is None:
        try:
            config = json.loads(COUNTY_CONFIG.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return SUPERIOR_COURT_ENABLED_DEFAULT
    source = (config.get("sources") or {}).get(f"maricopa_superior_court_{kind}") or {}
    return source.get("enabled", SUPERIOR_COURT_ENABLED_DEFAULT) is True


_PARTY_RE = re.compile(
    r'col-8 col-lg-4">\s*(.*?)\s*</div>\s*<div class="col-4 m-visibility bold-font">Relationship</div>\s*'
    r'<div class="col-8 col-lg-3">\s*(.*?)\s*</div>', re.S)
_DOCKET_DATE_RE = re.compile(r'>\s*(\d{1,2}/\d{1,2}/\d{4})\s*</div>\s*<div[^>]*>\s*[A-Z0-9]{3} - ', re.S)
_ANY_DATE_RE = re.compile(r'\b(\d{1,2}/\d{1,2}/\d{4})\b')


def _text(fragment: str) -> str:
    return htmllib.unescape(re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", fragment or ""))).strip()


def _d(s: str) -> date | None:
    try:
        return datetime.strptime(s, "%m/%d/%Y").date()
    except Exception:  # noqa: BLE001
        return None


class CourtUnavailable(RuntimeError):
    """The court answered, but not with a case page or a clear 'no cases found'."""


def parse_case(page: str, kind: str) -> dict | None:
    low = page.lower()
    if "server busy" in low or "please try again later" in low:
        raise CourtUnavailable("court server busy; stopped this source, cached cases are kept for the next run")
    if "no cases found" in low:
        return None
    t = re.sub(r"<script.*?</script>", "", page, flags=re.S)
    if "Case Number:" not in _text(t):
        raise CourtUnavailable("unrecognized court response; stopped this source rather than treating it as a missing case")
    parties = [(_text(n), _text(r)) for n, r in _PARTY_RE.findall(t)]
    parties = [(n, r) for n, r in parties if n and n.lower() != "party name"]
    file_date = None
    m = re.search(r"File Date:\s*</div>\s*<div[^>]*>\s*([\d/]+)", t)
    if m:
        file_date = _d(m.group(1))
    docs = t[t.find("Case Documents"):] if "Case Documents" in t else ""
    docket_dates = [d for d in (_d(x) for x in _ANY_DATE_RE.findall(_text(docs))) if d]
    earliest = min(docket_dates) if docket_dates else None
    ctype = None
    m = re.search(r"Case Type:\s*</div>\s*<div[^>]*>\s*([^<]+)", t)
    if m:
        ctype = _text(m.group(1))
    return {"parties": [{"name": n, "relationship": r} for n, r in parties],
            "file_date": file_date.isoformat() if file_date else None,
            "earliest_docket_date": earliest.isoformat() if earliest else None,
            "case_type": ctype}


def case_url(kind: str, number: str) -> str:
    return f"{HOST}/{KINDS[kind]['path']}/caseInfo.asp?caseNumber={number}"


def fetch_case(sess, throttle, kind: str, number: str) -> dict | None:
    r = get(sess, throttle, case_url(kind, number))
    r.raise_for_status()
    return parse_case(r.text, kind)


def _fmt(kind: str, year: int, n: int) -> str:
    return f"{KINDS[kind]['prefix']}{year}-{n:06d}"


def _event_date(case: dict) -> date | None:
    s = case.get("file_date") or case.get("earliest_docket_date")
    return date.fromisoformat(s) if s else None


def find_start(fetch, kind: str, target: date, latest: int) -> int:
    """Find the approximate first case on or before the window start (binary search)."""
    lo, hi = 1, latest
    while lo < hi:
        mid = (lo + hi) // 2
        c = None
        # Skip over small gaps in the numbering.
        for n in range(mid, min(mid + 5, latest + 1)):
            c = fetch(n)
            if c and _event_date(c):
                break
        d = _event_date(c) if c else None
        if d is None or d >= target:
            hi = mid
        else:
            lo = mid + 1
    return lo


def latest_number(fetch) -> int:
    """Highest existing case number for a year, or 0 when the year has no cases yet."""
    first = None
    for n in range(1, 16):
        c = fetch(n)
        if c is not None:
            first = n
            break
        if n >= 3:
            # New-year numbering starts at 1; a few misses means no cases yet.
            return 0
    if first is None:
        return 0
    hi = first
    step = 1000
    while fetch(hi + step) is not None:
        hi += step
        step *= 2
    top = hi + step
    while top - hi > 1:
        mid = (hi + top) // 2
        if fetch(mid) is None:
            top = mid
        else:
            hi = mid
    return hi


def run_scraper(out_dir: Path, kind: str, *, days_back: int = 7, start_number: int | None = None,
                max_cases: int = 1500, verbose: bool = True, today: date | None = None) -> dict:
    """Walk every case-number year that overlaps the window.

    Case numbers restart each January 1. A window crossing New Year therefore
    covers the end of the previous year and the start of the current year.
    An explicit start_number applies to the year in which the window begins.
    """
    k = KINDS[kind]
    if not superior_court_enabled(kind):
        raise RuntimeError(f"{k['source_id']} is disabled in config/counties/maricopa_az.json "
                           "(superiorcourt.maricopa.gov/robots.txt disallows /Docket/)")
    source_id = k["source_id"]
    today = today or date.today()
    cutoff = today - timedelta(days=days_back)
    sess = session()
    throttle = Throttle(4.0)
    out_dir = Path(out_dir)
    state_path = out_dir / f"{source_id}.state.json"
    cache_path = out_dir / f"{source_id}.cases_cache.json"
    cache: dict = {}
    if cache_path.exists():
        try:
            cache = json.loads(cache_path.read_text(encoding="utf-8"))
        except Exception:  # noqa: BLE001
            cache = {}
    errors: list[str] = []
    records: list[dict] = []
    blocked = False
    scanned = 0
    per_year: dict[str, dict] = {}

    def save_cache() -> None:
        out_dir.mkdir(parents=True, exist_ok=True)
        cache_path.write_text(json.dumps(cache, ensure_ascii=False), encoding="utf-8")

    try:
        for year in range(cutoff.year, today.year + 1):
            live: dict[int, dict | None] = {}

            def fetch(n: int, _year: int = year, _live: dict = live) -> dict | None:
                nonlocal scanned
                if n in _live:
                    return _live[n]
                num = _fmt(kind, _year, n)
                if num in cache:
                    _live[n] = cache[num]
                    return cache[num]
                case = fetch_case(sess, throttle, kind, num)
                scanned += 1
                _live[n] = case
                if case is not None:
                    cache[num] = case
                    if scanned % 25 == 0:
                        save_cache()
                        if verbose:
                            print(f"  [SuperiorCourt {kind}] {scanned} case pages read, at {num}", flush=True)
                return case

            if start_number is not None and year == cutoff.year:
                begin = int(start_number)
            else:
                # Binary search over an upper bound is wasteful at the start of a year,
                # but it works for both old and new years.
                latest = latest_number(fetch)
                if latest == 0:
                    per_year[str(year)] = {"cases_in_window": 0, "note": "no cases for this year"}
                    continue
                begin = find_start(fetch, kind, cutoff, latest)

            n = begin
            misses = 0
            year_count = 0
            while misses < 15:
                if scanned >= max_cases:
                    errors.append(f"stopped at max_cases={max_cases} during {year}; run again to continue from cache")
                    break
                num = _fmt(kind, year, n)
                case = fetch(n)
                if case is None:
                    misses += 1
                    n += 1
                    continue
                misses = 0
                d = _event_date(case)
                if d and cutoff <= d <= today:
                    payload = dict(case)
                    payload["case_number"] = num
                    records.append(wrap(f"maricopa_{kind}_{num}", source_id, case_url(kind, num), payload))
                    year_count += 1
                n += 1
            per_year[str(year)] = {"start_number": begin, "end_number": n - misses, "cases_in_window": year_count}
            if scanned >= max_cases:
                break
    except SourceBlocked as exc:
        errors.append(f"BLOCKED {exc}")
        blocked = True
    except Exception as exc:  # noqa: BLE001
        errors.append(f"{type(exc).__name__}: {exc}")
    finally:
        save_cache()

    out_dir.mkdir(parents=True, exist_ok=True)
    state_path.write_text(json.dumps({"window_start": cutoff.isoformat(), "years": per_year,
                                      "updated": today.isoformat()}), encoding="utf-8")
    stats = merge_write_jsonl(records, out_dir / f"{source_id}.jsonl")
    stats.update({"cases_scanned": scanned, "errors": errors, "blocked": blocked,
                  "window_start": cutoff.isoformat(), "per_year": per_year})
    if verbose:
        print(f"  [SuperiorCourt {kind}] {len(records)} cases in window, {scanned} case pages read; {per_year}",
              flush=True)
    return stats
