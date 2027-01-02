# RECON -- Maricopa County, Arizona (Phase 0)

Generated 2027-01-01 for the from-scratch build requested by Marcus. Portal fingerprints were not produced (launch file scopes fingerprinting to Build Mode).

Build verdict: **PARTIALLY_RESOLVED_BUILDABLE**

| Source | Category | Decision | Confidence | Access | Notes |
|---|---|---|---|---|---|
| Maricopa County Recorder -- public JSON API `maricopa_recorder_recordings` https://publicapi.recorder.maricopa.gov/documents/search | clerk_recordings | PULL (lead) | HIGH | API_ENDPOINT | 7-day window 12-25..01-01: NS 98, LP 26, ML 21, LN 129, SL 15, JG 238, PJ 37, PD 5, DC 84, TD 21. Detail endpoint gives party names (alphabetical, no roles). pageSize max 200, pageNumber paginates. The recorder website itself returns a Cloudflare challenge to plain HTTP; the API host does not. |
| Maricopa County Treasurer -- ArcGIS `maricopa_treasurer_tax_liens` https://services.arcgis.com/ykpntM6e3tHvzKRJ/arcgis/rest/services/ParcelLienDelinquent/FeatureServer | tax_certificates | PULL (lead) | HIGH | API_ENDPOINT | Layer 1 unsold lien parcels 2,199; layer 2 delinquent parcels 30,521. APN + address, no owner. Last edit 2026-12-26. robots on treasurer.maricopa.gov: Allow: /. |
| Maricopa County Justice Courts -- hearing calendars `maricopa_justice_court_evictions` https://justicecourts.maricopa.gov/app/courtrecords/CourtCalendars | court_eviction | PULL (lead) | MEDIUM | OPEN_PUBLIC_PORTAL | 26 courts; calendar rows list case number, date, "Eviction Action Hearing", parties. Case search is name/case-number only. Bulk data is a paid subscription (not used). |
| Superior Court probate `maricopa_superior_court_probate` https://www.superiorcourt.maricopa.gov/docket/ProbateCourtCases/caseSearch.asp | court_probate | PULL (lead) | MEDIUM | OPEN_PUBLIC_PORTAL | Search is by name or case number only. Case numbers PB<year>-NNNNNN are sequential; detail pages are plain HTML. PB2026-009800 earliest docket 12/31/2026; PB2026-009850 not found. |
| Superior Court civil `maricopa_superior_court_civil` https://www.superiorcourt.maricopa.gov/docket/CivilCourtCases/caseSearch.asp | court_civil | PULL (supporting) | MEDIUM | OPEN_PUBLIC_PORTAL | CV<year>-NNNNNN sequential; CV2026-063000 filed 12/30/2026; CV2026-063500 not found. Mostly debt collection; kept only when a defendant matches an Assessor owner. |
| Maricopa County Assessor -- parcel layer `maricopa_assessor_parcels` https://gis.mcassessor.maricopa.gov/arcgis/rest/services/Parcels/MapServer/0 | parcel_master | ENRICHMENT | HIGH | API_ENDPOINT | APN, OWNER_NAME, situs and mailing address. mcassessor.maricopa.gov website is behind a Cloudflare challenge; the gis host is not. |

robots notes: superiorcourt.maricopa.gov disallows `/Docket/` (capital D); live paths are lowercase `/docket/`. justicecourts.maricopa.gov has no robots.txt (404).

## Update 2027-01-01

Disabled by default: https://www.superiorcourt.maricopa.gov/robots.txt disallows /Docket/, including its lowercase equivalent /docket/. The court also returned server-busy replies. Probate signals still come from the Maricopa County Recorder's probate and death recordings (PJ/PD/DC).

Both Superior Court sources are disabled via sources.<source>.enabled = false in config/counties/maricopa_az.json; their code and saved raw data are retained. This supersedes the earlier interpretation of the lowercase path.
