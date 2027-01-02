"""
Shared helpers for the Maricopa County, AZ scrapers (built from scratch 2027-01-01
with the xcerebro county builder process, modelled on scrapers/_cook_common.py).

Wrapped-record JSONL contract: raw_record_id / source_id / source_url /
source_fetched_at / parser_confidence / raw_payload.

Access policy: honest User-Agent (same string the Cook/Cuyahoga build used), no
browser spoofing, polite spacing between requests, stop a source on any
Cloudflare / CAPTCHA challenge page (never try to get past it), no proxies.
"""

from __future__ import annotations

import json
import random
import time
from datetime import datetime, timezone
from pathlib import Path

import requests

USER_AGENT = "county-records-recon/0.1 (public records source verification)"

_CHALLENGE_MARKERS = ("just a moment...", "cf-chl", "challenge-platform", "cf-browser-verification",
                      "g-recaptcha-response\" required", "please verify you are human")


class SourceBlocked(RuntimeError):
    """Raised when a source answers with a bot-check / challenge page."""


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def session() -> requests.Session:
    s = requests.Session()
    s.headers.update({"User-Agent": USER_AGENT, "Accept-Language": "en-US,en;q=0.8"})
    return s


class Throttle:
    """Minimum spacing (plus small jitter) between requests to one host."""

    def __init__(self, min_interval_s: float, jitter_s: float = 1.0) -> None:
        self.min_interval_s = min_interval_s
        self.jitter_s = jitter_s
        self._last = 0.0

    def wait(self) -> None:
        gap = time.monotonic() - self._last
        need = self.min_interval_s + random.uniform(0, self.jitter_s)
        if gap < need:
            time.sleep(need - gap)
        self._last = time.monotonic()


def is_challenge(resp: requests.Response) -> bool:
    if resp.status_code in (403, 503) and "text/html" in (resp.headers.get("content-type") or ""):
        return True
    head = resp.text[:6000].lower() if resp.text else ""
    return any(m in head for m in _CHALLENGE_MARKERS[:5]) or "verify you are human" in head


def get(sess: requests.Session, throttle: Throttle, url: str, *, params: dict | None = None,
        timeout: int = 60) -> requests.Response:
    throttle.wait()
    r = sess.get(url, params=params, timeout=timeout)
    if is_challenge(r):
        raise SourceBlocked(f"bot-check page (HTTP {r.status_code}) at {url}")
    return r


def wrap(raw_record_id: str, source_id: str, source_url: str, payload: dict,
         parser_confidence: int = 95) -> dict:
    return {
        "raw_record_id": raw_record_id,
        "source_id": source_id,
        "source_url": source_url,
        "source_fetched_at": now_iso(),
        "parser_confidence": parser_confidence,
        "raw_payload": payload,
    }


def load_jsonl(path: Path) -> list[dict]:
    out: list[dict] = []
    if not path.exists():
        return out
    with path.open(encoding="utf-8") as fh:
        for line in fh:
            line = line.strip()
            if line:
                try:
                    out.append(json.loads(line))
                except json.JSONDecodeError:
                    continue
    return out


def merge_write_jsonl(records: list[dict], path: Path) -> dict:
    """Merge freshly pulled records into the file by raw_record_id (fresh wins)."""
    prior = {r["raw_record_id"]: r for r in load_jsonl(path) if r.get("raw_record_id")}
    new = 0
    for r in records:
        if r["raw_record_id"] not in prior:
            new += 1
        prior[r["raw_record_id"]] = r
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".jsonl.tmp")
    with tmp.open("w", encoding="utf-8") as fh:
        for r in prior.values():
            fh.write(json.dumps(r, ensure_ascii=False) + "\n")
    tmp.replace(path)
    return {"records_pulled": len(records), "new_record_count": new, "records_on_disk": len(prior)}
