"""Canonical PS3 title list seed for the coverage queue.

Source: niemasd/GameDB-PS3 release asset PS3.titles.json - a flat
{"BCAS-20001": "Ridge Racer 7", ...} mapping of disc serials to names
(sourced there from MiSTer Addons / Redump). SerialStation and RPCS3's
titles.yml carry the same ground truth in web form; this JSON is the
machine-readable version. Region derives from the serial prefix.
TTL/cache is the caller's file; this module only fetches + shapes.
"""
from __future__ import annotations

import json

from .fetcher import PoliteFetcher
from .ingest import region_from_title_id

GAMEDB_URL = "https://github.com/niemasd/GameDB-PS3/releases/latest/download/PS3.titles.json"


def fetch_gamedb_titles(fetcher: PoliteFetcher | None = None):
    # The release-asset download URL is github.com/.../releases/download,
    # which github.com/robots.txt disallows for crawlers; a Release asset
    # download is the API-intended machine path, so this one fetch opts
    # out of the robots check explicitly (rate-limited still applies).
    fetcher = fetcher or PoliteFetcher(min_interval=0.5, robots=False)
    r = fetcher.fetch_text(GAMEDB_URL)
    if not r.ok:
        raise RuntimeError(f"GameDB titles fetch failed: {r.error} (HTTP {r.status})")
    raw = json.loads(r.data)
    titles = []
    for serial, name in sorted(raw.items()):
        title_id = serial.replace("-", "").upper()
        if len(title_id) != 9:
            continue
        titles.append({
            "title_id": title_id,
            "disc_serial": serial.upper(),
            "title": str(name),
            "region": region_from_title_id(title_id),
        })
    return titles


def write_titles_csv(titles, path):
    import csv
    with open(path, "w", newline="") as f:
        w = csv.writer(f)
        w.writerow(["title_id", "disc_serial", "title", "region"])
        for t in titles:
            w.writerow([t["title_id"], t["disc_serial"], t["title"], t["region"]])
    return len(titles)
