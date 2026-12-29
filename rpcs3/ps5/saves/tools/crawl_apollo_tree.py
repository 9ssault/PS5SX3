#!/usr/bin/env python3
"""Fast Apollo crawl from a GitHub tree listing (/tmp/apollo_paths.txt):
download each PS3/<TITLEID>/<save>.zip, decrypt via the Apollo PFD layer,
ingest, then build the catalog."""
from __future__ import annotations

import json
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "pipeline"))

from ps5saves.catalog import build_catalog
from ps5saves.cli import Layout, load_games_conf_text
from ps5saves.fetcher import PoliteFetcher
from ps5saves.ingest import ingest_bytes_multi, sha256_bytes

RAW = "https://raw.githubusercontent.com/bucanero/apollo-saves/master/"


def main():
    root = Path(sys.argv[1])
    out = Path(sys.argv[2])
    paths = Path(sys.argv[3] if len(sys.argv) > 3 else "/tmp/apollo_paths.txt")
    titles_csv = Path("/tmp/titles.csv")
    lay = Layout(root)
    f = PoliteFetcher(min_interval=0.08, robots=False)
    conf_text = load_games_conf_text(lay.root)

    r = f.fetch_text(RAW + "PS3/games.txt")
    games = {}
    if r.ok:
        for line in r.data.decode("utf-8", "replace").splitlines():
            tid, _, name = line.partition("=")
            if tid.strip():
                games[tid.strip().upper()] = name.strip()

    zips = []
    for line in paths.read_text().splitlines():
        parts = line.strip().split(" ", 1)
        if len(parts) != 2:
            continue
        size, zp = int(parts[0]), parts[1]
        if zp.startswith("PS3/") and zp.lower().endswith(".zip") and size <= 30 * 1024 * 1024:
            zips.append(zp)
    ok = fail = 0
    print(f"zips to fetch: {len(zips)}", flush=True)
    for i, zp in enumerate(zips):
        tid = zp.split("/")[1]
        name = games.get(tid, tid)
        if i % 10 == 0:
            print(f"fetch {i+1}/{len(zips)} {zp}", flush=True)
        fr = f.fetch(RAW + zp)
        if not fr.ok:
            fail += 1
            continue
        prov = {"author": "Apollo saves DB", "description": "", "source_url": RAW + zp,
                "adapter": "apollo-saves", "adapter_version": "1.0", "title_id": tid,
                "title": name, "link_only": True, "redistributable": False,
                "apollo_decrypt": True, "apollo_games_conf": conf_text}
        try:
            ingest_bytes_multi(fr.data, Path(zp).name, prov, lay.db, lay.cold, lay.blobs, lay.publish)
            ok += 1
        except Exception as e:
            lay.db.quarantine(sha256_bytes(fr.data), f"{zp}: {e}")
            fail += 1
        if (i + 1) % 50 == 0:
            print(f"[{i+1}/{len(zips)}] ok={ok} fail={fail} saves={len(lay.db.all_manifests())}", flush=True)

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
