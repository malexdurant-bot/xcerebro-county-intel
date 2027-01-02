"""
Maricopa County, AZ -- Recorder recorded-document index via the Recorder's public
JSON API (https://publicapi.recorder.maricopa.gov). Built 2027-01-01.

Verified live 2027-01-01:
  GET /documents/search?documentCode=NS&beginDate=YYYY-MM-DD&endDate=YYYY-MM-DD&pageSize=200
      -> {"searchResults": [{recordingNumber, recordingDate, documentCode, ...}], "totalResults": N}
      pageSize max 200; pageNumber=2,3,... returns the next pages.
  GET /documents/{recordingNumber} -> {names: [...alphabetical party list...], restricted, ...}
  GET /documentcodes/short -> code list.
The recorder website (recorder.maricopa.gov) answers plain HTTP with a Cloudflare
challenge; this API host does not. If the API ever answers with a challenge page,
the source stops (SourceBlocked) -- no attempt is made to get past it.

Doc types pulled:
  NS notice of trustee sale   LP lis pendens          ML mechanics lien
  LN lien (general)          SL state tax lien       JG judgment
  PJ probate                 PD probate deed         DC death certificate
  TD trustee deed

Pacing: >= 2 s (+ jitter) between requests, sequential, one session.
"""

from __future__ import annotations

import argparse
import sys
from datetime import date, timedelta
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from scrapers._maricopa_common import (SourceBlocked, Throttle, get, merge_write_jsonl,  # noqa: E402
                                       session, wrap)

API = "https://publicapi.recorder.maricopa.gov"
SOURCE_ID = "recorder_maricopa"
DOC_TYPES = {
    "NS": "NOTICE OF TRUSTEES SALE",
    "LP": "LIS PENDENS",
    "ML": "MECHANICS LIEN",
    "LN": "LIEN",
    "SL": "STATE TAX LIEN",
    "JG": "JUDGMENT",
    "PJ": "PROBATE",
    "PD": "PROBATE DEED",
    "DC": "DEATH CERTIFICATE",
    "TD": "TRUSTEES DEED",
}
PAGE_SIZE = 200


def _iso(d: str) -> str | None:
    try:
        m, dd, y = d.split("-")
        return f"{int(y):04d}-{int(m):02d}-{int(dd):02d}"
    except Exception:  # noqa: BLE001
        return None


def search(sess, throttle, code: str, begin: date, end: date) -> tuple[list[dict], int]:
    rows: list[dict] = []
    total = 0
    page = 1
    while True:
        params = {"documentCode": code, "beginDate": begin.isoformat(), "endDate": end.isoformat(),
                  "pageSize": PAGE_SIZE}
        if page > 1:
            params["pageNumber"] = page
        r = get(sess, throttle, f"{API}/documents/search", params=params)
        r.raise_for_status()
        data = r.json()
        batch = data.get("searchResults") or []
        if page == 1:
            total = int(data.get("totalResults") or 0)
        rows.extend(batch)
        if not batch or len(rows) >= total or len(batch) < PAGE_SIZE or page > 50:
            break
        page += 1
    return rows, total


def run_scraper(out_dir: Path, *, days_back: int = 7, doc_types: list[str] | None = None,
                end: date | None = None, fetch_detail: bool = True, verbose: bool = True) -> dict:
    end = end or date.today()
    begin = end - timedelta(days=days_back)
    codes = doc_types or list(DOC_TYPES)
    sess = session()
    throttle = Throttle(2.0)
    errors: list[str] = []
    per_type: dict[str, dict] = {}
    records: list[dict] = []
    blocked = False
    for code in codes:
        if blocked:
            break
        try:
            rows, total = search(sess, throttle, code, begin, end)
        except SourceBlocked as exc:
            errors.append(f"{code}: BLOCKED {exc}")
            per_type[code] = {"status": "blocked", "records": 0}
            blocked = True
            break
        except Exception as exc:  # noqa: BLE001
            errors.append(f"{code}: {type(exc).__name__}: {exc}")
            per_type[code] = {"status": "error", "records": 0}
            continue
        n = 0
        for row in rows:
            num = str(row.get("recordingNumber") or "").strip()
            if not num:
                continue
            names: list[str] = []
            restricted = None
            if fetch_detail:
                try:
                    d = get(sess, throttle, f"{API}/documents/{num}", timeout=30)
                    if d.ok:
                        det = d.json()
                        names = [str(x).strip() for x in (det.get("names") or []) if str(x).strip()]
                        restricted = det.get("restricted")
                except SourceBlocked as exc:
                    errors.append(f"{code} detail {num}: BLOCKED {exc}")
                    blocked = True
                    break
                except Exception as exc:  # noqa: BLE001
                    errors.append(f"{code} detail {num}: {type(exc).__name__}: {exc}")
            payload = {
                "recording_number": num,
                "recording_date": _iso(row.get("recordingDate") or ""),
                "doc_type_code": code,
                "doc_type_display": (row.get("documentCode") or "").strip(),
                "doc_type_name": DOC_TYPES.get(code, code),
                "names": names,
                "restricted": restricted,
            }
            records.append(wrap(f"maricopa_rec_{num}", SOURCE_ID, f"{API}/documents/{num}", payload,
                                95 if names else 70))
            n += 1
        per_type[code] = {"status": "blocked_partial" if blocked else "ok", "records": n, "total_reported": total}
        if verbose:
            print(f"  [Recorder] {code} {DOC_TYPES.get(code, '')}: {n} records (reported {total})", flush=True)
    stats = merge_write_jsonl(records, Path(out_dir) / f"{SOURCE_ID}.jsonl")
    stats.update({"per_type": per_type, "errors": errors, "blocked": blocked,
                  "window": [begin.isoformat(), end.isoformat()]})
    return stats


def main() -> int:
    ap = argparse.ArgumentParser(description="Maricopa Recorder recorded documents (public API)")
    ap.add_argument("--out-dir", default=str(REPO_ROOT / "runs" / "maricopa_az" / "smoke" / "raw"))
    ap.add_argument("--days-back", type=int, default=7)
    ap.add_argument("--doc-types", default=",".join(DOC_TYPES))
    a = ap.parse_args()
    st = run_scraper(Path(a.out_dir), days_back=a.days_back, doc_types=[c for c in a.doc_types.split(",") if c])
    print(st)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
