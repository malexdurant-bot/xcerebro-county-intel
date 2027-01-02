"""
Maricopa County, AZ -- Treasurer lien / delinquent parcels (ArcGIS open data).
https://services.arcgis.com/ykpntM6e3tHvzKRJ/arcgis/rest/services/ParcelLienDelinquent/FeatureServer
  layer 1 = Unsold Lien Parcels (delinquent parcels whose tax lien is for sale / unsold)
  layer 2 = Delinquent Tax Parcels (taxes owing other than the current year)
Built 2027-01-01. Fields: APN, PropertyFullStreetAddress, DeedNumber. maxRecordCount 2000.
Pacing >= 3 s between page requests.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from scrapers._maricopa_common import SourceBlocked, Throttle, get, merge_write_jsonl, session, wrap  # noqa: E402

BASE = "https://services.arcgis.com/ykpntM6e3tHvzKRJ/arcgis/rest/services/ParcelLienDelinquent/FeatureServer"
SOURCE_ID = "treasurer_tax_lien_maricopa"
LAYERS = {1: "unsold_lien", 2: "delinquent"}
PAGE = 2000


def fetch_layer(sess, throttle, layer: int, cap: int | None = None) -> list[dict]:
    rows: list[dict] = []
    offset = 0
    while True:
        r = get(sess, throttle, f"{BASE}/{layer}/query", params={
            "where": "1=1", "outFields": "APN,APNDashSplit,PropertyFullStreetAddress,DeedNumber",
            "returnGeometry": "false", "orderByFields": "OBJECTID", "resultOffset": offset,
            "resultRecordCount": PAGE, "f": "json"}, timeout=90)
        r.raise_for_status()
        d = r.json()
        if d.get("error"):
            raise RuntimeError(f"layer {layer}: {d['error']}")
        feats = [f.get("attributes") or {} for f in d.get("features") or []]
        rows.extend(feats)
        if cap and len(rows) >= cap:
            return rows[:cap]
        if len(feats) < PAGE and not d.get("exceededTransferLimit"):
            break
        if not feats:
            break
        offset += len(feats)
    return rows


def run_scraper(out_dir: Path, *, layers: list[int] | None = None, delinquent_cap: int | None = None,
                verbose: bool = True) -> dict:
    sess = session()
    throttle = Throttle(3.0)
    errors: list[str] = []
    per_layer: dict[str, dict] = {}
    records: list[dict] = []
    blocked = False
    for layer in layers or list(LAYERS):
        kind = LAYERS[layer]
        try:
            rows = fetch_layer(sess, throttle, layer, delinquent_cap if layer == 2 else None)
        except SourceBlocked as exc:
            errors.append(f"{kind}: BLOCKED {exc}")
            per_layer[kind] = {"status": "blocked", "records": 0}
            blocked = True
            break
        except Exception as exc:  # noqa: BLE001
            errors.append(f"{kind}: {type(exc).__name__}: {exc}")
            per_layer[kind] = {"status": "error", "records": 0}
            continue
        seen = set()
        for row in rows:
            apn = (row.get("APN") or "").strip()
            if not apn or apn in seen:
                continue
            seen.add(apn)
            payload = {"apn": apn, "apn_dash": row.get("APNDashSplit"), "kind": kind,
                       "property_address": (row.get("PropertyFullStreetAddress") or "").strip() or None,
                       "deed_number": row.get("DeedNumber")}
            records.append(wrap(f"maricopa_treas_{kind}_{apn}", SOURCE_ID, f"{BASE}/{layer}", payload))
        per_layer[kind] = {"status": "ok", "records": len(seen)}
        if verbose:
            print(f"  [Treasurer] {kind}: {len(seen)} parcels", flush=True)
    stats = merge_write_jsonl(records, Path(out_dir) / f"{SOURCE_ID}.jsonl")
    stats.update({"per_layer": per_layer, "errors": errors, "blocked": blocked})
    return stats


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out-dir", default=str(REPO_ROOT / "runs" / "maricopa_az" / "smoke" / "raw"))
    ap.add_argument("--delinquent-cap", type=int, default=None)
    a = ap.parse_args()
    print(run_scraper(Path(a.out_dir), delinquent_cap=a.delinquent_cap))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
