"""
Maricopa County, AZ -- Justice Courts eviction hearings from the public court calendars.
https://justicecourts.maricopa.gov/app/courtrecords/CourtCalendars  (26 justice courts)
Each court: /app/courtrecords/CourtCalendar?id=<court>&startdate=M/D/YYYY&length=<days>
Built 2027-01-01. Verified live: rows carry case number, date, time, event title
("Eviction Action Hearing - ...") and party names; the first party listed is the
plaintiff (landlord), following rows are defendants (tenants).
The case-search form only searches by name / business / case number, so it cannot
list new filings by date; the calendars list scheduled hearings by date.
Pacing >= 4 s between requests. Stops on any challenge page.
"""

from __future__ import annotations

import argparse
import html as htmllib
import re
import sys
from datetime import date
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from scrapers._maricopa_common import SourceBlocked, Throttle, get, merge_write_jsonl, session, wrap  # noqa: E402

BASE = "https://justicecourts.maricopa.gov/app/courtrecords"
SOURCE_ID = "justice_court_evictions_maricopa"

_WRAP_SPLIT = re.compile(r'id="MainContent_CourtCalendarRepeater_DivCaseCalendarWrapper_\d+"')
_CASE_RE = re.compile(r'CaseInfo_\d+"\s+href="([^"]*)"[^>]*>\s*([^<]+?)\s*<')
_DATE_RE = re.compile(r'DivStartDateLiteral_\d+"[^>]*>\s*([\d/]+)')
_TITLE_RE = re.compile(r'DivType_\d+"[^>]*>(.*?)</div>', re.S)
_P1_RE = re.compile(r'DivPartyName1_\d+"[^>]*>(.*?)</div>', re.S)
_P2_RE = re.compile(r'jc-cc-case-party2 jc-t-data">(.*?)</div>', re.S)


def _text(fragment: str) -> str:
    return htmllib.unescape(re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", fragment or ""))).strip()


def discover_courts(sess, throttle) -> list[tuple[str, str]]:
    r = get(sess, throttle, f"{BASE}/CourtCalendars")
    r.raise_for_status()
    out = []
    for m in re.finditer(r'href="CourtCalendar\?id=(\d+)[^"]*"[^>]*>([^<]*)<', r.text):
        out.append((m.group(1), htmllib.unescape(m.group(2)).strip()))
    return out


def parse_calendar(page: str, court_id: str, court_name: str) -> list[dict]:
    parts = _WRAP_SPLIT.split(page)[1:]
    cases: list[dict] = []
    cur: dict | None = None
    for seg in parts:
        m = _CASE_RE.search(seg)
        if m:
            title = _text(_TITLE_RE.search(seg).group(1)) if _TITLE_RE.search(seg) else ""
            p1 = _text(_P1_RE.search(seg).group(1)) if _P1_RE.search(seg) else ""
            d = _DATE_RE.search(seg)
            cur = {"case_number": m.group(2).strip(), "case_href": m.group(1),
                   "hearing_date": d.group(1) if d else None, "event_title": title,
                   "plaintiff": p1 or None, "defendants": [], "court_id": court_id, "court_name": court_name}
            cases.append(cur)
        elif cur is not None:
            p2 = _P2_RE.search(seg)
            if p2:
                name = _text(p2.group(1))
                if name:
                    cur["defendants"].append(name)
    return cases


def _iso(d: str | None) -> str | None:
    try:
        m, dd, y = (d or "").split("/")
        return f"{int(y):04d}-{int(m):02d}-{int(dd):02d}"
    except Exception:  # noqa: BLE001
        return None


def run_scraper(out_dir: Path, *, start: date | None = None, length_days: int = 14,
                max_courts: int | None = None, verbose: bool = True) -> dict:
    start = start or date.today()
    sess = session()
    throttle = Throttle(4.0)
    errors: list[str] = []
    records: list[dict] = []
    per_court: dict[str, int] = {}
    blocked = False
    try:
        courts = discover_courts(sess, throttle)
    except SourceBlocked as exc:
        return {"records_pulled": 0, "new_record_count": 0, "errors": [f"BLOCKED {exc}"], "blocked": True}
    if max_courts:
        courts = courts[:max_courts]
    for cid, cname in courts:
        url = f"{BASE}/CourtCalendar?id={cid}&startdate={start.month}/{start.day}/{start.year}&length={length_days}"
        try:
            r = get(sess, throttle, url)
            r.raise_for_status()
        except SourceBlocked as exc:
            errors.append(f"{cname}: BLOCKED {exc}")
            blocked = True
            break
        except Exception as exc:  # noqa: BLE001
            errors.append(f"{cname}: {type(exc).__name__}: {exc}")
            continue
        rows = [c for c in parse_calendar(r.text, cid, cname) if "eviction" in (c["event_title"] or "").lower()]
        per_court[cname] = len(rows)
        for c in rows:
            c["hearing_date_iso"] = _iso(c["hearing_date"])
            href = c.pop("case_href", "")
            src_url = f"{BASE}/{href}" if href and not href.startswith("http") else (href or url)
            records.append(wrap(f"maricopa_jc_{c['case_number']}", SOURCE_ID, src_url, c))
        if verbose:
            print(f"  [JusticeCourts] {cname}: {len(rows)} eviction hearings", flush=True)
    # de-dup by case number (a case can have several hearings)
    uniq = {r["raw_record_id"]: r for r in records}
    stats = merge_write_jsonl(list(uniq.values()), Path(out_dir) / f"{SOURCE_ID}.jsonl")
    stats.update({"per_court": per_court, "courts": len(courts), "errors": errors, "blocked": blocked,
                  "window": [start.isoformat(), length_days]})
    return stats


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out-dir", default=str(REPO_ROOT / "runs" / "maricopa_az" / "smoke" / "raw"))
    ap.add_argument("--length-days", type=int, default=14)
    ap.add_argument("--max-courts", type=int, default=None)
    a = ap.parse_args()
    print(run_scraper(Path(a.out_dir), length_days=a.length_days, max_courts=a.max_courts))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
