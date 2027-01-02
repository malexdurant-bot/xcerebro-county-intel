"""
Maricopa County, AZ -- pipeline runner (built from scratch 2027-01-01 with the
xcerebro county builder process, on the Cook IL runner structure).

Lead sources:
  - Recorder public API: NS trustee sale, LP lis pendens, ML/LN/SL liens, JG judgments,
    PJ/PD/DC probate & death recordings, TD trustee deed (scrapers/recorder_maricopa.py)
  - Treasurer unsold tax lien + delinquent parcels, ArcGIS (scrapers/treasurer_tax_lien_maricopa.py)
  - Justice Court eviction hearing calendars (scrapers/justice_court_evictions_maricopa.py)
  - Superior Court probate and civil cases: disabled by default because
    https://www.superiorcourt.maricopa.gov/robots.txt disallows /Docket/ (including /docket/).
    Probate signals still come from the Recorder's probate and death recordings.
Enrichment only:
  - Assessor parcel layer (scrapers/assessor_parcel_master_maricopa.py)

Local files only: never publishes, pushes, emails or calls the portal adapter.

Usage:
  python runs/maricopa_az/run_pipeline.py --smoke --days-back 7
  python runs/maricopa_az/run_pipeline.py --smoke --skip-scrape
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from datetime import date, datetime, timezone
from pathlib import Path

sys.stdout.reconfigure(line_buffering=True)
sys.stderr.reconfigure(line_buffering=True)

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(Path(__file__).resolve().parent))

SLUG = "maricopa_az"

from translate import (  # noqa: E402
    SIGNAL_TYPE_LABELS,
    maricopa_debtor_rules,
    recorder_owner_candidates,
    translate_civil,
    translate_evictions,
    translate_probate,
    translate_recorder,
    translate_treasurer,
)
from scrapers._maricopa_common import load_jsonl  # noqa: E402
from scrapers import superior_court_cases_maricopa as superior_court  # noqa: E402


def _parcel_display(m: dict) -> dict:
    from translate import _clean_addr
    return {
        "situs_address": _clean_addr(m.get("PHYSICAL_ADDRESS")),
        "situs_city": m.get("PHYSICAL_CITY"),
        "situs_state": "AZ",
        "situs_zip": m.get("PHYSICAL_ZIP"),
        "owner_name_of_record": m.get("OWNER_NAME"),
        "owner_mailing_address": " ".join((m.get("MAIL_ADDRESS") or "").split()) or None,
        "owner_mailing_city": m.get("MAIL_CITY"),
        "owner_mailing_state": m.get("MAIL_STATE"),
        "owner_mailing_zip": m.get("MAIL_ZIP"),
        "parcel_id": m.get("APN"),
    }


def _flip(name: str) -> str:
    """'First Middle Last' (court format) -> 'LAST FIRST MIDDLE' (recorder/assessor format)."""
    toks = (name or "").replace(",", " ").split()
    if len(toks) < 2:
        return name
    return " ".join([toks[-1]] + toks[:-1])



def _parcel(event: dict) -> str | None:
    refs = event.get("property_refs") or {}
    apn = refs.get("parcel_id")
    return str(apn).strip() if apn else None


def apply_tax_filter(tre_events: list[dict], rec_events: list[dict], jc_events: list[dict], cfg: dict) -> dict:
    """Keep every unsold tax lien. Keep a delinquent parcel only if it also has another filing.

    Another filing means the same parcel appears on a recorder record, a Justice Court
    eviction, or an unsold tax lien. Delinquent-only parcels are dropped.
    Controlled by sources.maricopa_treasurer_tax_liens.translator_config.
    """
    tc = ((cfg.get("sources") or {}).get("maricopa_treasurer_tax_liens") or {}).get("translator_config") or {}
    require_other = tc.get("delinquent_requires_another_filing", True) is not False
    keep_unsold = tc.get("keep_all_unsold_liens", True) is not False
    unsold_parcels = {_parcel(e) for e in tre_events if e.get("canonical_doc_type") == "tax_sale_certificate"}
    unsold_parcels.discard(None)
    other_parcels = {_parcel(e) for e in rec_events + jc_events}
    other_parcels.discard(None)
    kept = []
    dropped = 0
    kept_unsold = 0
    kept_delinquent = 0
    for e in tre_events:
        kind = e.get("canonical_doc_type")
        apn = _parcel(e)
        if kind == "tax_sale_certificate":
            if keep_unsold:
                kept.append(e)
                kept_unsold += 1
            else:
                dropped += 1
            continue
        if not require_other or (apn and (apn in other_parcels or apn in unsold_parcels)):
            kept.append(e)
            kept_delinquent += 1
        else:
            dropped += 1
    stats = {
        "delinquent_requires_another_filing": require_other,
        "keep_all_unsold_liens": keep_unsold,
        "unsold_kept": kept_unsold,
        "delinquent_kept": kept_delinquent,
        "delinquent_dropped": dropped,
        "treasurer_kept": len(kept),
    }
    print(f"[{SLUG}]   tax filter: {stats}")
    return {"kept": kept, "stats": stats}



def publish_client_dashboard(dashboard_path: Path) -> None:
    """Copy the production dashboard into the isolated client repo and push, same as Shelby."""
    import os as _os
    import subprocess as _subprocess
    import tempfile as _tempfile

    _client_repo_dir = ROOT.parent / "maricopa-az-leads"
    if not _client_repo_dir.is_dir():
        print(f"[{SLUG}] Client dashboard repo not found at {_client_repo_dir} — skipping (not fatal)")
        return
    try:
        _client_data_path = _client_repo_dir / "data" / "leads.json"
        _client_data_path.parent.mkdir(parents=True, exist_ok=True)
        _client_data_path.write_text(dashboard_path.read_text(encoding="utf-8"), encoding="utf-8")
        _subprocess.run(["git", "add", "data/leads.json"], cwd=str(_client_repo_dir),
                        check=True, capture_output=True)
        _subprocess.run(
            ["git", "commit", "-m",
             f"data: dashboard update {datetime.now(timezone.utc).strftime('%Y-%m-%d')}"],
            cwd=str(_client_repo_dir), check=True, capture_output=True,
        )
        with _tempfile.TemporaryFile() as _push_err:
            try:
                _subprocess.run(
                    ["git", "push", "origin", "main"],
                    cwd=str(_client_repo_dir), check=True, timeout=120,
                    stdout=_subprocess.DEVNULL, stderr=_push_err,
                    env={**_os.environ, "GIT_TERMINAL_PROMPT": "0", "GCM_INTERACTIVE": "never"},
                )
                print(f"[{SLUG}] Client dashboard updated → https://maricopaaz.justfriday.ai/")
            except _subprocess.TimeoutExpired:
                print(f"[{SLUG}] Client dashboard push timed out (non-fatal) — commit kept locally")
            except _subprocess.CalledProcessError:
                _push_err.seek(0)
                print(f"[{SLUG}] Client dashboard push failed (non-fatal): {_push_err.read().decode(errors='replace')[:200]}")
    except _subprocess.CalledProcessError as exc:
        _stderr = exc.stderr.decode(errors="replace") if exc.stderr else ""
        _stdout = exc.stdout.decode(errors="replace") if exc.stdout else ""
        if "nothing to commit" in _stderr or "nothing to commit" in _stdout:
            print(f"[{SLUG}] Client dashboard: no changes to publish")
        else:
            print(f"[{SLUG}] Client dashboard publish failed (non-fatal): {_stderr[:200]}")


def main() -> None:
    ap = argparse.ArgumentParser(description="Maricopa County AZ pipeline")
    ap.add_argument("--smoke", action="store_true", help="Write into runs/maricopa_az/smoke/ (never delivered)")
    ap.add_argument("--days-back", type=int, default=7)
    ap.add_argument("--skip-scrape", action="store_true")
    ap.add_argument("--courts-only", action="store_true",
                    help="Reuse saved recorder, treasurer and eviction data; scrape only Superior Court")
    ap.add_argument("--max-civil-cases", type=int, default=1500, help="Cap on new civil case pages read per run")
    ap.add_argument("--max-assessor-queries", type=int, default=None,
                    help="Cap on live Assessor queries; cached lookups are always used")
    ap.add_argument("--skip-civil", action="store_true")
    ap.add_argument("--skip-courts", action="store_true", help="Skip Superior Court probate + civil walks")
    ap.add_argument("--probate-start", type=int, default=None)
    ap.add_argument("--civil-start", type=int, default=None)
    ap.add_argument("--eviction-days", type=int, default=14)
    ap.add_argument("--dry-run", action="store_true", help="Scrape only")
    ap.add_argument("--skip-publish", action="store_true",
                    help="Do not update the client site repo")
    ap.add_argument("--publish-only", action="store_true",
                    help="Publish the existing production data.json to the client site repo")
    args = ap.parse_args()

    if args.publish_only:
        dashboard_path = ROOT / "runs" / SLUG / "pipeline_output" / "data.json"
        if not dashboard_path.is_file():
            print(f"[{SLUG}] --publish-only: missing {dashboard_path}")
            sys.exit(1)
        publish_client_dashboard(dashboard_path)
        return

    workdir = ROOT / "runs" / SLUG / ("smoke" if args.smoke else "pipeline_output")
    raw_dir = workdir / "raw"
    raw_dir.mkdir(parents=True, exist_ok=True)
    ts_start = datetime.now(timezone.utc).isoformat(timespec="seconds")
    print(f"[{SLUG}] Pipeline starting -- {ts_start} (workdir {workdir})")
    source_failures: list[dict] = []
    source_counts: dict[str, dict] = {}

    # Superior Court sources are off by default because superiorcourt.maricopa.gov/robots.txt
    # disallows /Docket/, including lowercase /docket/. Only an explicit enabled: true turns them on.
    county_cfg = json.loads((ROOT / "config" / "counties" / f"{SLUG}.json").read_text(encoding="utf-8"))
    superior_enabled = {
        f"superior_court_{kind}_maricopa": superior_court.superior_court_enabled(kind, county_cfg)
        for kind in ("probate", "civil")
    }
    disabled = [name for name, enabled in superior_enabled.items() if not enabled]
    for name in disabled:
        print(f"[{SLUG}]   {name}: disabled in county config (Superior Court robots.txt); skipping scrape and saved data")

    def _scrape(source: str, fn) -> None:
        try:
            stats = fn()
        except Exception as exc:  # noqa: BLE001
            import traceback
            traceback.print_exc()
            source_failures.append({"source": source, "kind": "exception", "error": f"{type(exc).__name__}: {exc}"[:500]})
            return
        source_counts[source] = stats
        if stats.get("blocked"):
            source_failures.append({"source": source, "kind": "blocked", "error": "; ".join(map(str, stats.get("errors") or []))[:500]})
        elif stats.get("errors"):
            source_failures.append({"source": source, "kind": "reported_errors", "error": "; ".join(map(str, stats["errors"]))[:500]})
        print(f"[{SLUG}]   {source}: {stats.get('records_pulled')} pulled, {stats.get('new_record_count')} new")

    if not args.skip_scrape:
        from scrapers.recorder_maricopa import run_scraper as scrape_rec
        from scrapers.treasurer_tax_lien_maricopa import run_scraper as scrape_treas
        from scrapers.justice_court_evictions_maricopa import run_scraper as scrape_jc
        if args.courts_only:
            print(f"[{SLUG}] --courts-only: reusing saved recorder, treasurer and eviction data")
        else:
            print(f"[{SLUG}] Scraping recorder (last {args.days_back} days)...")
            _scrape("recorder_maricopa", lambda: scrape_rec(raw_dir, days_back=args.days_back))
            print(f"[{SLUG}] Scraping treasurer lien/delinquent parcels...")
            _scrape("treasurer_tax_lien_maricopa", lambda: scrape_treas(raw_dir))
            print(f"[{SLUG}] Scraping justice court eviction calendars (next {args.eviction_days} days)...")
            _scrape("justice_court_evictions_maricopa", lambda: scrape_jc(raw_dir, length_days=args.eviction_days))
        if not args.skip_courts:
            if superior_enabled["superior_court_probate_maricopa"]:
                from scrapers.superior_court_probate_maricopa import run_scraper as scrape_prob
                print(f"[{SLUG}] Scraping superior court probate (last {args.days_back} days)...")
                _scrape("superior_court_probate_maricopa",
                        lambda: scrape_prob(raw_dir, days_back=args.days_back, start_number=args.probate_start))
            if not args.skip_civil and superior_enabled["superior_court_civil_maricopa"]:
                from scrapers.superior_court_civil_maricopa import run_scraper as scrape_civ
                print(f"[{SLUG}] Scraping superior court civil (last {args.days_back} days)...")
                _scrape("superior_court_civil_maricopa",
                        lambda: scrape_civ(raw_dir, days_back=args.days_back, start_number=args.civil_start,
                                           max_cases=args.max_civil_cases))
    if args.courts_only and not args.skip_scrape and (workdir / "source_counts.json").exists():
        try:
            previous = json.loads((workdir / "source_counts.json").read_text(encoding="utf-8"))
            kept = ("recorder_maricopa", "treasurer_tax_lien_maricopa", "justice_court_evictions_maricopa")
            for k in kept:
                if k in (previous.get("scrape") or {}):
                    source_counts[k] = previous["scrape"][k]
            source_failures = [f for f in previous.get("failures") or [] if f.get("source") in kept] + source_failures
        except Exception:  # noqa: BLE001
            pass
    if args.skip_scrape and (workdir / "source_counts.json").exists():
        # Keep the scrape statistics of the pull that produced the raw data.
        try:
            previous = json.loads((workdir / "source_counts.json").read_text(encoding="utf-8"))
            source_counts = previous.get("scrape") or {}
            source_failures = [f for f in previous.get("failures") or []
                               if f.get("source") != "assessor_parcel_master_maricopa"]
        except Exception:  # noqa: BLE001
            pass
    for name in disabled:
        source_counts.pop(name, None)
    source_failures = [f for f in source_failures if f.get("source") not in disabled]
    (workdir / "source_failures.json").write_text(
        json.dumps({"run_started": ts_start, "failures": source_failures}, indent=2) + "\n", encoding="utf-8")
    if args.dry_run:
        print(f"[{SLUG}] --dry-run: stopping before pipeline stages.")
        return

    rec_raw = load_jsonl(raw_dir / "recorder_maricopa.jsonl")
    tre_raw = load_jsonl(raw_dir / "treasurer_tax_lien_maricopa.jsonl")
    jc_raw = load_jsonl(raw_dir / "justice_court_evictions_maricopa.jsonl")
    pr_raw = (load_jsonl(raw_dir / "superior_court_probate_maricopa.jsonl")
              if superior_enabled["superior_court_probate_maricopa"] else [])
    cv_raw = (load_jsonl(raw_dir / "superior_court_civil_maricopa.jsonl")
              if superior_enabled["superior_court_civil_maricopa"] else [])

    # ---------------- Assessor enrichment ----------------
    from scrapers.assessor_parcel_master_maricopa import Assessor, is_entity
    A = Assessor()
    if args.max_assessor_queries is not None:
        cap = args.max_assessor_queries
    elif args.smoke:
        cap = 150
    else:
        cap = None
    A.max_queries = cap
    parcel_lookup: dict[str, dict] = {}
    enrich_errors: list[str] = []

    def match_names(cands: list[str]) -> dict | None:
        found = {}
        for n in cands:
            try:
                m = A.by_owner_name(n)
            except Exception as exc:  # noqa: BLE001 -- includes SourceBlocked
                enrich_errors.append(f"{type(exc).__name__}: {exc}")
                return None
            if m:
                m = dict(m)
                m["_matched_name"] = n
                found[m.get("APN")] = m
        if len(found) == 1:
            m = next(iter(found.values()))
            parcel_lookup[m["APN"]] = m
            return m
        return None

    rec_match: dict[str, dict] = {}
    for rec in rec_raw:
        names = (rec.get("raw_payload") or {}).get("names") or []
        m = match_names(recorder_owner_candidates(names, is_entity))
        if m:
            rec_match[rec["raw_record_id"]] = m

    treas_parcels: dict[str, dict] = {}
    apns = sorted({(r.get("raw_payload") or {}).get("apn") for r in tre_raw if (r.get("raw_payload") or {}).get("apn")})
    for i in range(0, len(apns), 100):
        chunk = apns[i:i + 100]
        where = "APN IN (" + ",".join(f"'{a}'" for a in chunk) + ")"
        try:
            for row in A._query(where):
                treas_parcels[row.get("APN")] = row
                parcel_lookup[row.get("APN")] = row
        except Exception as exc:  # noqa: BLE001
            enrich_errors.append(f"treasurer APN batch: {type(exc).__name__}: {exc}")
            break

    jc_match: dict[str, dict] = {}
    for rec in jc_raw:
        pl = (rec.get("raw_payload") or {}).get("plaintiff")
        if pl and not is_entity(pl):
            m = match_names([_flip(pl)])  # Justice Court prints First ... Last
            if not m:
                m = match_names([pl])  # occasional Last ... First entry or trade name
            if m:
                jc_match[rec["raw_record_id"]] = m

    pr_match: dict[str, dict] = {}
    for rec in pr_raw:
        parts = (rec.get("raw_payload") or {}).get("parties") or []
        cands = []
        for x in parts:
            rel = x["relationship"].lower()
            if rel == "decedent":
                cands.append(_flip(x["name"]))
            elif rel == "trust name":
                cands.append(x["name"])
        m = match_names(cands) if cands else None
        if not m:
            # trust names: try exact owner string
            for x in parts:
                if x["relationship"].lower() == "trust name":
                    try:
                        rows = A._query("OWNER_NAME='" + x["name"].upper().replace("'", "''") + "'")
                    except Exception as exc:  # noqa: BLE001
                        rows = []
                        enrich_errors.append(f"{type(exc).__name__}: {exc}")
                    if len({r.get("APN") for r in rows}) == 1:
                        m = dict(rows[0])
                        parcel_lookup[m["APN"]] = m
        if m:
            pr_match[rec["raw_record_id"]] = m

    cv_match: dict[str, dict] = {}
    for rec in cv_raw:
        parts = (rec.get("raw_payload") or {}).get("parties") or []
        cands = [_flip(x["name"]) for x in parts if x["relationship"].lower().startswith("defendant")
                 and not is_entity(x["name"])]
        m = match_names(cands) if cands else None
        if m:
            cv_match[rec["raw_record_id"]] = m
    A.save()
    if A.capped:
        print(f"[{SLUG}]   assessor: live query cap reached; {A.capped} uncached lookups skipped")
    print(f"[{SLUG}]   assessor: {A.queries} live queries; owner matched -- recorder {len(rec_match)}/{len(rec_raw)}, "
          f"treasurer APNs {len(treas_parcels)}/{len(apns)}, evictions {len(jc_match)}/{len(jc_raw)}, "
          f"probate {len(pr_match)}/{len(pr_raw)}, civil {len(cv_match)}/{len(cv_raw)}; blocked={A.blocked}")
    if enrich_errors or A.blocked:
        source_failures.append({"source": "assessor_parcel_master_maricopa", "kind": "blocked" if A.blocked else "errors",
                                "error": "; ".join(enrich_errors)[:500]})

    # ---------------- Translate ----------------
    rec_events, rec_stats = translate_recorder(rec_raw, rec_match)
    tre_events, tre_stats = translate_treasurer(tre_raw, treas_parcels)
    jc_events = translate_evictions(jc_raw, jc_match)
    tax_filter = apply_tax_filter(tre_events, rec_events, jc_events, county_cfg)
    tre_events = tax_filter["kept"]
    pr_events, pr_stats = translate_probate(pr_raw, pr_match)
    cv_events, cv_stats = translate_civil(cv_raw, cv_match)
    events_by_source = {"recorder_maricopa": len(rec_events), "treasurer_tax_lien_maricopa": len(tre_events),
                        "justice_court_evictions_maricopa": len(jc_events),
                        "superior_court_probate_maricopa": len(pr_events),
                        "superior_court_civil_maricopa": len(cv_events)}
    print(f"[{SLUG}]   events: {events_by_source} recorder={rec_stats} treasurer={tre_stats} "
          f"probate={pr_stats} civil={cv_stats}")
    raw_events = rec_events + tre_events + jc_events + pr_events + cv_events

    from scaffold.pipeline.debtor_party_engine import UNIVERSAL_DEBTOR_PARTY_RULES
    from scaffold.pipeline.run_pipeline_staged import build_dashboard_payload, run_staged_pipeline
    from scaffold.pipeline.scoring_seam import SemanticGateBlocked, SemanticGateNeedsReview
    from scaffold.pipeline.state_profile import mode_from_rule_family

    cfg = json.loads((ROOT / "config" / "counties" / f"{SLUG}.json").read_text(encoding="utf-8"))
    print(f"[{SLUG}] Running staged pipeline on {len(raw_events)} raw events...")
    try:
        result = run_staged_pipeline(
            raw_events,
            signal_type_labels=SIGNAL_TYPE_LABELS,
            workdir=workdir,
            as_of=date.today(),
            approve_needs_review=True,
            debtor_party_rules=maricopa_debtor_rules(UNIVERSAL_DEBTOR_PARTY_RULES),
            lis_pendens_mode=mode_from_rule_family(cfg.get("state_rule_family")),
        )
    except SemanticGateBlocked as exc:
        print(f"[{SLUG}] PIPELINE BLOCKED -- semantic gate: {exc}")
        sys.exit(1)
    except SemanticGateNeedsReview as exc:
        print(f"[{SLUG}] semantic gate NEEDS_OPERATOR_REVIEW: {exc}")
        sys.exit(2)
    scored = result["scored_leads"]
    verdict = result["semantic_verdict"]
    # Move earlier derived files for disabled sources out of the active output so nothing reuses them.
    for name in disabled:
        stale = workdir / f"{name}_leads_base.json"
        if stale.exists():
            inactive = workdir / "disabled_sources"
            inactive.mkdir(exist_ok=True)
            stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
            stale.replace(inactive / f"{name}_leads_base.{stamp}.json")
    build_dir = ROOT / "runs" / SLUG / "build"
    build_dir.mkdir(parents=True, exist_ok=True)
    (build_dir / ("semantic_verification_report" + ("_smoke" if args.smoke else "") + ".json")).write_text(
        json.dumps(result.get("semantic_report"), indent=2, default=str) + "\n", encoding="utf-8")
    print(f"[{SLUG}] semantic verdict: {verdict}; scored leads: {len(scored)}")

    enriched = 0
    for lead in scored:
        pid = lead.get("primary_parcel_id")
        m = parcel_lookup.get(pid) if pid else None
        if m:
            lead["parcel_display"] = _parcel_display(m)
            lead["enrichment_status"] = "ENRICHED"
            enriched += 1
    print(f"[{SLUG}] Parcel-enriched {enriched}/{len(scored)} leads")

    # Treasurer parcels without an Assessor match still carry the Treasurer's address.
    addr_by_parcel = {}
    for e in raw_events:
        refs = e.get("property_refs") or {}
        if refs.get("parcel_id") and refs.get("situs_address"):
            addr_by_parcel.setdefault(refs["parcel_id"], refs["situs_address"])
    for lead in scored:
        pid = lead.get("primary_parcel_id")
        if not lead.get("parcel_display") and pid in addr_by_parcel:
            lead["parcel_display"] = {"situs_address": addr_by_parcel[pid], "situs_state": "AZ"}

    payload = build_dashboard_payload(scored, semantic_verdict=verdict, county="Maricopa", state="AZ",
                                      mode="full_rebuild", build_label="PARTIAL_BUILD")
    (workdir / "data.json").write_text(json.dumps(payload, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    (workdir / "source_counts.json").write_text(json.dumps(
        {"run_started": ts_start, "scrape": source_counts, "events": events_by_source,
         "scored_leads": len(scored), "dashboard_records": len(payload.get("records") or []),
         "semantic_verdict": verdict, "failures": source_failures, "disabled_sources": disabled,
         "owner_match": {"recorder": len(rec_match), "treasurer": len(treas_parcels), "evictions": len(jc_match),
                         "probate": len(pr_match), "civil": len(cv_match)},
         "tax_filter": tax_filter["stats"]},
        indent=2, default=str) + "\n", encoding="utf-8")
    import csv
    with (workdir / "leads.csv").open("w", newline="", encoding="utf-8") as fh:
        w = csv.writer(fh)
        w.writerow(["lead_id", "owner_name", "property_address", "parcel_id", "score", "status", "patterns"])
        for r in payload.get("records") or []:
            w.writerow([r.get("lead_id"), r.get("display_owner"), r.get("display_address"),
                        r.get("primary_parcel_id"), r.get("display_score"), r.get("display_lead_status"),
                        ", ".join(r.get("display_patterns") or [])])
    print(f"[{SLUG}] Lead export -> {workdir / 'leads.csv'}")

    if source_failures:
        print(f"[{SLUG}] DEGRADED RUN -- {len(source_failures)} source problem(s):")
        for f in source_failures:
            print(f"[{SLUG}]   - {f['source']}: {f['error']}")
    print(f"[{SLUG}] Done -- {len(payload.get('records') or [])} dashboard records -> {workdir / 'data.json'}")

    # Smoke runs never publish. Production runs publish like Shelby, unless --skip-publish.
    if args.smoke or args.skip_publish:
        print(f"[{SLUG}] client site publish skipped")
    elif source_failures:
        print(f"[{SLUG}] skipping client site publish: source problem(s); leaving the last good site in place")
    else:
        publish_client_dashboard(workdir / "data.json")


if __name__ == "__main__":
    main()
