"""
Maricopa County, AZ -- Assessor parcel layer (enrichment only, never a lead source).
https://gis.mcassessor.maricopa.gov/arcgis/rest/services/Parcels/MapServer/0
Built 2027-01-01. Fields used: APN, OWNER_NAME, PHYSICAL_ADDRESS, PHYSICAL_CITY,
MAIL_ADDRESS, MAIL_CITY, MAIL_STATE.

Lookups: by APN (treasurer layers) and by owner name (recorder / court parties).
A name match is accepted only when it resolves to exactly ONE parcel (or several
parcels owned by the same owner string at one address); otherwise unresolved.
Results are cached on disk. Pacing >= 1.5 s between requests.
"""

from __future__ import annotations

import json
import re
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from scrapers._maricopa_common import SourceBlocked, Throttle, get, session  # noqa: E402

LAYER = "https://gis.mcassessor.maricopa.gov/arcgis/rest/services/Parcels/MapServer/0/query"
FIELDS = "APN,APN_DASH,OWNER_NAME,PHYSICAL_ADDRESS,PHYSICAL_CITY,PHYSICAL_ZIP,MAIL_ADDRESS,MAIL_CITY,MAIL_STATE,MAIL_ZIP"
CACHE = REPO_ROOT / "data" / "cache" / "maricopa_assessor_cache.json"

_ENTITY_RE = re.compile(
    r"\b(LLC|L L C|INC|CORP|CORPORATION|COMPANY|CO|BANK|N A|ASSOCIATION|ASSN|HOA|SERVICING|MORTGAGE|"
    r"FINANCIAL|FUNDING|LOAN|CAPITAL|CREDIT|DEPARTMENT|STATE OF|COUNTY|CITY OF|UNITED STATES|SECRETARY|"
    r"SERVICES?|GROUP|HOLDINGS|PARTNERS|LP|L P|CORP|TRUSTEE|TITLE|AGENCY|AUTHORITY|DISTRICT|CHURCH|"
    r"UNIVERSITY|SCHOOL|HOSPITAL|FUND|INVESTMENTS?|PROPERTIES|HOMES|VENTURES|MANAGEMENT)\b", re.I)


def is_entity(name: str) -> bool:
    return bool(_ENTITY_RE.search(name or ""))


def norm(s: str) -> str:
    return re.sub(r"\s+", " ", re.sub(r"[^A-Z0-9/& ]", " ", (s or "").upper())).strip()


class Assessor:
    def __init__(self, cache_path: Path = CACHE) -> None:
        self.sess = session()
        self.throttle = Throttle(1.5, 0.7)
        self.cache_path = cache_path
        self.cache: dict = {}
        if cache_path.exists():
            try:
                self.cache = json.loads(cache_path.read_text(encoding="utf-8"))
            except Exception:  # noqa: BLE001
                self.cache = {}
        self.queries = 0
        self.max_queries: int | None = None
        self.capped = 0
        self.blocked = False

    def save(self) -> None:
        self.cache_path.parent.mkdir(parents=True, exist_ok=True)
        self.cache_path.write_text(json.dumps(self.cache), encoding="utf-8")

    def _query(self, where: str) -> list[dict]:
        key = "q:" + where
        if key in self.cache:
            return self.cache[key]
        if self.blocked:
            return []
        if self.max_queries is not None and self.queries >= self.max_queries:
            self.capped += 1
            return []
        try:
            r = get(self.sess, self.throttle, LAYER, params={
                "where": where, "outFields": FIELDS, "returnGeometry": "false", "f": "json"}, timeout=45)
            self.queries += 1
            data = r.json()
            if data.get("error"):
                return []
            rows = [f.get("attributes") or {} for f in data.get("features") or []]
        except SourceBlocked:
            self.blocked = True
            raise
        except Exception:  # noqa: BLE001
            return []
        self.cache[key] = rows
        if self.queries % 100 == 0:
            self.save()
        return rows

    def by_apn(self, apn: str) -> dict | None:
        apn = re.sub(r"[^0-9A-Z]", "", (apn or "").upper())
        if not apn:
            return None
        rows = self._query(f"APN='{apn}'")
        return rows[0] if rows else None

    def by_owner_name(self, name: str) -> dict | None:
        """Unique parcel whose owner string starts with 'LAST FIRST' (recorder format)."""
        n = norm(name)
        toks = n.split()
        if len(toks) < 2 or is_entity(name):
            return None
        prefix = " ".join(toks[:2]).replace("'", "''")
        rows = self._query(f"OWNER_NAME LIKE '{prefix}%'")
        if not rows:
            return None
        # Keep parcels where every token of the recorded name appears in the owner string.
        want = set(toks)
        hits = [r for r in rows if want <= set(norm(r.get("OWNER_NAME") or "").replace("/", " ").split())]
        if not hits:
            return None
        apns = {r.get("APN") for r in hits}
        if len(apns) == 1:
            out = dict(hits[0])
            out["_match"] = "owner_name_unique"
            return out
        return None
