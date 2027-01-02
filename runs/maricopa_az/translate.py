"""
Maricopa County, AZ -- raw scraper output -> raw_event_record translators.
Built 2027-01-01 on the Cook IL translator contract (runs/cook_il/translate.py).

Party names on the Recorder index come back as one alphabetical list with no
roles, so the property owner is identified by matching the names against the
Assessor owner of record (unique match only). Where a unique owner match exists,
that owner is the lead subject. Where none exists, the event is still emitted
with its names and the debtor engine decides (review when it cannot tell).
"""

from __future__ import annotations

import re

SOURCE_ROLE = "PRIMARY_EVENT_SOURCE"

SIGNAL_TYPE_LABELS: dict[str, str] = {
    "notice_of_substitute_trustee_sale": "Notice of Trustee Sale",
    "lis_pendens": "Lis Pendens",
    "mechanics_lien": "Mechanics Lien",
    "judgment_lien": "Lien",
    "state_tax_lien": "State Tax Lien",
    "abstract_of_judgment": "Judgment",
    "probate": "Probate",
    "trustees_deed_upon_sale": "Trustee Deed (completed trustee sale)",
    "tax_sale_certificate": "Unsold Tax Lien Parcel",
    "tax_foreclosure_notice": "Delinquent Property Tax",
    "eviction_filing": "Eviction Hearing (Justice Court)",
    "civil_judgment": "Civil Case (Superior Court)",
}

RECORDER_MAP = {
    "NS": "notice_of_substitute_trustee_sale",
    "LP": "lis_pendens",
    "ML": "mechanics_lien",
    "LN": "judgment_lien",
    "SL": "state_tax_lien",
    "JG": "abstract_of_judgment",
    "PJ": "probate",
    "PD": "probate",
    "DC": "probate",
    "TD": "trustees_deed_upon_sale",
}


def _party(name, name_type: str, raw_role: str | None = None) -> dict | None:
    name = (name or "").strip()
    if not name:
        return None
    return {"name": name, "name_type": name_type, "raw_role": raw_role}


def _event(rec: dict, *, source_id: str, raw_doc_type: str, canonical: str, parties: list,
           property_refs: dict, parser_name: str, instrument_number=None, recorded_date=None,
           event_date=None, amounts=None, body=None) -> dict:
    return {
        "raw_event_id": rec["raw_record_id"],
        "source_id": source_id,
        "source_role": SOURCE_ROLE,
        "raw_doc_type": raw_doc_type,
        "canonical_doc_type": canonical,
        "instrument_number": instrument_number,
        "recorded_date": recorded_date,
        "event_date": event_date,
        "source_url": rec.get("source_url") or "about:blank",
        "parties": [p for p in parties if p],
        "document_body_text": body,
        "property_refs": {"parcel_id": None, "situs_address": None, "legal_description": None,
                          "case_number": None, **property_refs},
        "amounts": amounts or [],
        "evidence_ids": [],
        "parser_name": parser_name,
        "parser_version": "1",
        "parser_confidence": rec.get("parser_confidence"),
        "captured_at": rec.get("source_fetched_at"),
    }


def recorder_owner_candidates(names: list[str], is_entity) -> list[str]:
    return [n for n in names if n and not is_entity(n)]


def translate_recorder(wrapped: list[dict], owner_match: dict[str, dict]) -> tuple[list[dict], dict]:
    """owner_match: raw_record_id -> assessor parcel dict for the matched owner."""
    events = []
    stats = {"matched_owner": 0, "by_code": {}}
    for rec in wrapped:
        p = rec.get("raw_payload") or {}
        code = p.get("doc_type_code")
        canonical = RECORDER_MAP.get(code)
        if not canonical:
            continue
        stats["by_code"][code] = stats["by_code"].get(code, 0) + 1
        names = p.get("names") or []
        m = owner_match.get(rec["raw_record_id"])
        parties = []
        if m:
            stats["matched_owner"] += 1
            parties.append(_party(m.get("OWNER_NAME"), "TP", "assessor_owner_of_record"))
        for n in names:
            if m and n.upper() == (m.get("_matched_name") or "").upper():
                continue
            # The Recorder index does not label grantor/grantee roles.
            parties.append(_party(n, "OTHER", "recorder_party_unlabeled"))
        refs = {}
        if m:
            refs = {"parcel_id": m.get("APN"), "situs_address": _clean_addr(m.get("PHYSICAL_ADDRESS"))}
        events.append(_event(rec, source_id="recorder_maricopa", raw_doc_type=p.get("doc_type_display") or code,
                             canonical=canonical, parties=parties, property_refs=refs,
                             parser_name="recorder_maricopa", instrument_number=p.get("recording_number"),
                             recorded_date=p.get("recording_date"), event_date=p.get("recording_date")))
    return events, stats


def _clean_addr(a: str | None) -> str | None:
    """Street portion only; the Assessor separates street, city and ZIP with multiple spaces."""
    if not a or not a.strip():
        return None
    return re.split(r"\s{2,}", a.strip(), maxsplit=1)[0].strip() or None


def translate_treasurer(wrapped: list[dict], parcels: dict[str, dict]) -> tuple[list[dict], dict]:
    events = []
    stats = {"unsold_lien": 0, "delinquent": 0, "owner_found": 0}
    for rec in wrapped:
        p = rec.get("raw_payload") or {}
        kind = p.get("kind")
        canonical = "tax_sale_certificate" if kind == "unsold_lien" else "tax_foreclosure_notice"
        stats[kind] = stats.get(kind, 0) + 1
        m = parcels.get(p.get("apn") or "")
        parties = []
        if m and m.get("OWNER_NAME"):
            stats["owner_found"] += 1
            parties.append(_party(m["OWNER_NAME"], "TP", "assessor_owner_of_record"))
        addr = _clean_addr(p.get("property_address")) or (_clean_addr(m.get("PHYSICAL_ADDRESS")) if m else None)
        events.append(_event(rec, source_id="treasurer_tax_lien_maricopa",
                             raw_doc_type="UNSOLD TAX LIEN PARCEL" if kind == "unsold_lien" else "DELINQUENT TAX PARCEL",
                             canonical=canonical, parties=parties,
                             property_refs={"parcel_id": p.get("apn"), "situs_address": addr},
                             parser_name="treasurer_tax_lien_maricopa",
                             instrument_number=f"MCTREAS-{kind}-{p.get('apn')}"))
    return events, stats


def translate_evictions(wrapped: list[dict], owner_match: dict[str, dict]) -> list[dict]:
    events = []
    for rec in wrapped:
        p = rec.get("raw_payload") or {}
        parties = [_party(p.get("plaintiff"), "PL", "calendar_first_party_plaintiff")]
        parties += [_party(d, "DF", "calendar_defendant") for d in p.get("defendants") or []]
        m = owner_match.get(rec["raw_record_id"])
        refs = {"case_number": p.get("case_number")}
        if m:
            refs.update({"parcel_id": m.get("APN"), "situs_address": _clean_addr(m.get("PHYSICAL_ADDRESS"))})
        events.append(_event(rec, source_id="justice_court_evictions_maricopa",
                             raw_doc_type=p.get("event_title") or "EVICTION ACTION HEARING",
                             canonical="eviction_filing", parties=parties, property_refs=refs,
                             parser_name="justice_court_evictions_maricopa",
                             instrument_number=p.get("case_number"), event_date=p.get("hearing_date_iso")))
    return events


def translate_probate(wrapped: list[dict], owner_match: dict[str, dict]) -> tuple[list[dict], dict]:
    events = []
    stats = {"decedent": 0, "ward": 0, "trust": 0, "other": 0}
    for rec in wrapped:
        p = rec.get("raw_payload") or {}
        parties_in = p.get("parties") or []
        rel = {x["relationship"].lower(): x["name"] for x in parties_in}
        subject = None
        if "decedent" in rel:
            subject, kind = rel["decedent"], "decedent"
        elif "ward" in rel:
            subject, kind = rel["ward"], "ward"
        elif "trust name" in rel:
            subject, kind = rel["trust name"], "trust"
        else:
            kind = "other"
        stats[kind] += 1
        if subject is None or subject.lower().startswith("minor"):
            # Minors' guardianships, adoptions and cases without a named property subject
            # are not lead events.
            continue
        parties = []
        m = owner_match.get(rec["raw_record_id"])
        if subject and not subject.lower().startswith("minor"):
            parties.append(_party(subject, "TP", f"probate_{kind}"))
        for x in parties_in:
            if x["name"] != subject:
                parties.append(_party(x["name"], "OTHER", f"probate_{x['relationship'].lower().replace(' ', '_')}"))
        refs = {"case_number": p.get("case_number")}
        if m:
            refs.update({"parcel_id": m.get("APN"), "situs_address": _clean_addr(m.get("PHYSICAL_ADDRESS"))})
        d = p.get("earliest_docket_date") or p.get("file_date")
        events.append(_event(rec, source_id="superior_court_probate_maricopa", raw_doc_type=f"PROBATE CASE ({kind})",
                             canonical="probate", parties=parties, property_refs=refs,
                             parser_name="superior_court_probate_maricopa",
                             instrument_number=p.get("case_number"), event_date=d, recorded_date=d))
    return events, stats


def translate_civil(wrapped: list[dict], owner_match: dict[str, dict]) -> tuple[list[dict], dict]:
    """Only civil cases whose defendant uniquely matches an Assessor owner become events."""
    events = []
    stats = {"total": 0, "defendant_owner_match": 0}
    for rec in wrapped:
        stats["total"] += 1
        m = owner_match.get(rec["raw_record_id"])
        if not m:
            continue
        stats["defendant_owner_match"] += 1
        p = rec.get("raw_payload") or {}
        parties = [_party(m.get("OWNER_NAME"), "DF", "assessor_owner_of_record_defendant")]
        for x in p.get("parties") or []:
            if x["relationship"].lower().startswith("plaintiff"):
                parties.append(_party(x["name"], "PL", "civil_plaintiff"))
        d = p.get("file_date") or p.get("earliest_docket_date")
        events.append(_event(rec, source_id="superior_court_civil_maricopa", raw_doc_type="CIVIL CASE",
                             canonical="civil_judgment", parties=parties,
                             property_refs={"case_number": p.get("case_number"), "parcel_id": m.get("APN"),
                                            "situs_address": _clean_addr(m.get("PHYSICAL_ADDRESS"))},
                             parser_name="superior_court_civil_maricopa",
                             instrument_number=p.get("case_number"), event_date=d, recorded_date=d))
    return events, stats


# Maricopa-only rules: the lead subject is the Assessor owner uniquely matched to a
# named party, or the decedent/ward/trust named by the probate court. Unlabeled
# parties are OTHER, so they are never guessed to be the lead subject.
def maricopa_debtor_rules(universal: dict) -> dict:
    rules = dict(universal)
    for canonical in set(RECORDER_MAP.values()):
        rules[canonical] = {
            "expected_debtor_name_type": "TP",
            "fallback_debtor_name_type": None,
            "filer_name_types": [],
            "debtor_source": "STRUCTURED",
            "known_filer_role": "unlabeled recorder party or court petitioner",
        }
    return rules
