#!/usr/bin/env python3
"""Crawl the whole Apollo saves PS3 database into the catalog pipeline.

Reads apollo-saves PS3/games.txt (1803 titles), pulls every saves.txt,
downloads each save zip, ingests with the Apollo PFD decrypt layer
(games.conf from apollo-patches), publishes manifests, builds + signs the
catalog. Skips what is already in the database (idempotent re-run)."""
from __future__ import annotations

import json
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "pipeline"))

from ps5saves import pfd as pfd_mod
from ps5saves.catalog import build_catalog
from ps5saves.cli import Layout, load_games_conf_text
from ps5saves.fetcher import PoliteFetcher
from ps5saves.ingest import ingest_bytes_multi, sha256_bytes

BASE = "https://raw.githubusercontent.com/bucanero/apollo-saves/master/PS3"


def main():
    root = Path(sys.argv[1] if len(sys.argv) > 1 else "/home/abc/ps5-14.42/catalog-build")
    out = Path(sys.argv[2] if len(sys.argv) > 2 else "/home/abc/ps5-14.42/catalog-out")
    titles_csv = Path(sys.argv[3]) if len(sys.argv) > 3 else Path("/tmp/titles.csv")
    lay = Layout(root)
    f = PoliteFetcher(min_interval=0.12, robots=False)
    conf_text = load_games_conf_text(lay.root)
    sections = pfd_mod.parse_games_conf(conf_text)
    done_ok = 0
    done_skip = 0
    done_fail = 0

    r = f.fetch_text(BASE + "/games.txt")
    if not r.ok:
        raise SystemExit(f"games.txt: {r.error}")
    games = {}
    for line in r.data.decode("utf-8", "replace").splitlines():
        tid, _, name = line.partition("=")
        tid = tid.strip().upper()
        if tid:
            games[tid] = name.strip()

    for i, (tid, name) in enumerate(sorted(games.items())):
        sr = f.fetch_text(f"{BASE}/{tid}/saves.txt")
        if not sr.ok:
            continue
        zips = []
        for line in sr.data.decode("utf-8", "replace").splitlines():
            zn, _, desc = line.partition("=")
            zn = zn.strip()
            if zn.lower().endswith(".zip"):
                zips.append((zn, desc.strip()))
        for zn, desc in zips:
            url = f"{BASE}/{tid}/{zn}"
            fr = f.fetch(url)
            if not fr.ok:
                done_fail += 1
                continue
            prov = {
                "author": "Apollo saves DB", "description": desc,
                "source_url": url, "adapter": "apollo-saves", "adapter_version": "1.0",
                "title_id": tid, "title": name, "link_only": True, "redistributable": False,
                "apollo_decrypt": True, "apollo_games_conf": conf_text,
            }
            before = len(lay.db.all_manifests())
            try:
                mans = ingest_bytes_multi(fr.data, zn, prov, lay.db, lay.cold, lay.blobs, lay.publish)
                done_ok += 1
            except Exception as e:                       # one bad zip never sinks the crawl
                lay.db.quarantine(sha256_bytes(fr.data), f"{tid}/{zn}: {e}")
                done_fail += 1
        if (i + 1) % 100 == 0:
            print(f"[{i+1}/{len(games)}] ok={done_ok} fail={done_fail} saves={len(lay.db.all_manifests())}", flush=True)

    titles = []
    if titles_csv.exists():
        for line in titles_csv.read_text().splitlines()[1:]:
            c = line.split(",")
            if c and len(c[0]) == 9:
                titles.append(c[0])
    idx = build_catalog(lay.publish, lay.blobs, out, titles=titles)
    print("CATALOG", json.dumps({k: idx[k] for k in ("save_count", "installable", "shard_count")}), flush=True)


if __name__ == "__main__":
    main()
