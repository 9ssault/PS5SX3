"""CLI: ingest local saves, build the signed catalog, scrape sources.

    python -m ps5saves.cli seed-demo --root work/
    python -m ps5saves.cli ingest path/to/SAVE.zip --root work/ --author handle
    python -m ps5saves.cli build-catalog --root work/ --out catalog/ [--sign-key key.pem]
    python -m ps5saves.cli scrape --titles titles.txt --adapter archive-org --dry-run
    python -m ps5saves.cli gen-key --out signing.pem
"""
from __future__ import annotations

import argparse
import csv
import json
import struct
import sys
from pathlib import Path

from . import sfo as sfo_mod
from .adapters import default_adapters
from .catalog import build_catalog
from .fetcher import PoliteFetcher
from .ingest import PipelineDB, ingest_path


class Layout:
    def __init__(self, root: Path):
        self.root = Path(root)
        self.db_path = self.root / "catalog.sqlite"
        self.cold = self.root / "cold"
        self.blobs = self.root / "blobs" / "sha256"
        self.publish = self.root / "published"
        for d in (self.cold, self.blobs, self.publish):
            d.mkdir(parents=True, exist_ok=True)
        self.db = PipelineDB(self.db_path)


def read_titles(path: Path):
    ids = []
    for line in Path(path).read_text().splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        tid = line.split(",")[0].strip().upper()
        if len(tid) == 9:
            ids.append(tid)
    return ids


PNG_1X1 = bytes.fromhex(
    "89504e470d0a1a0d0000000d49484452000000010000000108060000001f15c489"
    "0000000a49444154789c6360000000020001e221bc330000000049454e44ae426082")


def make_demo_save(folder: Path, title_id: str, savedata_id: str, title: str, gold: int, level: int):
    folder.mkdir(parents=True, exist_ok=True)
    s = sfo_mod.Sfo()
    s.set_string("TITLE_ID", title_id)
    s.set_string("SAVEDATA_ID", savedata_id)
    s.set_string("TITLE", title)
    s.set_string("CATEGORY", "SD")
    s.set_string("SAVEDATA_DIRECTORY", folder.name)
    s.set_string("SUB_TITLE", "Demo completed save (synthetic fixture)")
    s.set_string("DETAIL", "Seeded by ps5saves seed-demo; not a real game save.")
    s.set_string("APP_VERSION", "01.00")
    s.set_int("ATTRIBUTE", 0)
    (folder / "PARAM.SFO").write_bytes(sfo_mod.build(s))
    (folder / "ICON0.PNG").write_bytes(PNG_1X1)
    data = bytearray(256)
    struct.pack_into("<I", data, 16, gold)      # recipe field 'gold'
    struct.pack_into("<I", data, 20, level)     # recipe field 'level'
    data[24] = 1                                # recipe flag 'unlocked'
    (folder / "SAVE.DAT").write_bytes(bytes(data))


DEMO_TITLES = [
    ("TEST00001", "TEST00001-DEMO01", "Demo Adventure", 999999, 99),
    ("TEST00002", "TEST00002-DEMO01", "Demo Racer", 5000, 12),
    ("BLUS30001", "BLUS30001-DEMO01", "Catalog Example", 12345, 50),
]


def cmd_seed_demo(args):
    lay = Layout(Path(args.root))
    src = lay.root / "demo-saves"
    for tid, sid, title, gold, level in DEMO_TITLES:
        folder = src / f"{tid}-{sid.split('-')[-1]}"
        make_demo_save(folder, tid, sid, title, gold, level)
        m = ingest_path(folder, {"author": "ps5sx3-seed", "region": "US" if tid.startswith("BLUS") else "",
                                 "description": "Synthetic demo fixture (safe to redistribute).",
                                 "tags": ["demo"], "adapter": "seed-demo",
                                 "verified_on": [{"build": "pipeline-selftest", "method": "static"}]},
                        lay.db, lay.cold, lay.blobs, lay.publish)
        print(f"seeded {m['title_id']} id={m['id']} state={m['decrypt']['state']}")
    out = Path(args.out) if args.out else lay.root / "catalog"
    idx = build_catalog(lay.publish, lay.blobs, out, titles=[t[0] for t in DEMO_TITLES],
                        signing_key=Path(args.sign_key) if args.sign_key else None)
    print(f"catalog: {idx['save_count']} saves, {idx['installable']} installable -> {out}")
    return 0


GAMES_CONF_URL = "https://raw.githubusercontent.com/bucanero/apollo-patches/main/PS3/games.conf"


def load_games_conf_text(root: Path, source: str = ""):
    """games.conf from a local path, a URL, or the cached default URL."""
    from .fetcher import PoliteFetcher
    if source and Path(source).exists():
        return Path(source).read_text(errors="replace")
    cache = Path(root) / "games.conf"
    if not source and cache.exists():
        return cache.read_text(errors="replace")
    r = PoliteFetcher(min_interval=0.5).fetch_text(source or GAMES_CONF_URL)
    if not r.ok:
        raise SystemExit(f"games.conf fetch failed: {r.error} (HTTP {r.status})")
    cache.parent.mkdir(parents=True, exist_ok=True)
    cache.write_bytes(r.data)
    return r.data.decode("latin-1")


def cmd_ingest(args):
    lay = Layout(Path(args.root))
    prov = {"author": args.author, "region": args.region, "disc_serial": args.disc_serial,
            "decrypt_state": args.decrypt_state or None,
            "game_version": args.game_version, "description": args.description,
            "tags": [t for t in args.tags.split(",") if t] if args.tags else [],
            "source_url": args.source_url, "adapter": "local-import",
            "title_id": args.title_id, "redistributable": not args.link_only,
            "link_only": args.link_only}
    if args.apollo_decrypt:
        prov["apollo_decrypt"] = True
        prov["apollo_games_conf"] = load_games_conf_text(lay.root, args.games_conf)
    try:
        m = ingest_path(Path(args.path), prov, lay.db, lay.cold, lay.blobs, lay.publish)
    except Exception as e:
        print(f"REJECTED {args.path}: {e}", file=sys.stderr)
        return 2
    print(json.dumps({"id": m["id"], "title_id": m["title_id"], "state": m["decrypt"]["state"],
                      "blob_sha256": m.get("blob_sha256", "")}, indent=2))
    return 0


def cmd_build(args):
    lay = Layout(Path(args.root))
    titles = read_titles(Path(args.titles)) if args.titles else []
    block = set()
    if args.blocklist:
        block = {l.strip() for l in Path(args.blocklist).read_text().splitlines() if l.strip()}
    idx = build_catalog(lay.publish, lay.blobs, Path(args.out), titles=titles, blocklist=block,
                        signing_key=Path(args.sign_key) if args.sign_key else None)
    print(json.dumps(idx, indent=2))
    return 0


def cmd_scrape(args):
    fetcher = PoliteFetcher(min_interval=args.interval)
    adapters = {a.name: a for a in default_adapters(fetcher)}
    if args.adapter not in adapters:
        print(f"unknown adapter {args.adapter}; choose from {sorted(adapters)}", file=sys.stderr)
        return 2
    titles = read_titles(Path(args.titles)) if args.titles else []
    records = adapters[args.adapter].discover(titles)
    print(json.dumps({"adapter": args.adapter, "titles": titles, "candidates": records,
                      "health": fetcher.health}, indent=2))
    if not args.dry_run:
        lay = Layout(Path(args.root))
        for rec in records:
            lay.db.enqueue(rec["source"], rec["file_url"], rec.get("title_hint", ""))
        print(f"enqueued {len(records)} candidate(s) into {lay.db_path}", file=sys.stderr)
    return 0


def _parse_known(items):
    known = {}
    for it in items or []:
        k, _, v = it.partition("=")
        try:
            known[k.strip().lower()] = float(v)
        except ValueError:
            raise SystemExit(f"bad --known {it!r} (want stat=value, e.g. cash=5000)")
    return known


def _print_table(rows, limit=50):
    print(f"{'#':>3} {'file':24} {'off':>8} {'type':5} {'endian':7} {'value':>14} {'stat':11} {'conf':5} note")
    for i, c in enumerate(rows[:limit]):
        print(f"{i+1:>3} {c['file']:24} {c['offset']:>8} {c['type']:5} {c['endian']:7} {c['value']:>14g} {(c.get('stat') or '-'):11} {c['confidence']:5.2f} {c.get('note','')}")
    if len(rows) > limit:
        print(f"... and {len(rows) - limit} more (full table in --out JSON)")


def cmd_scan_values(args):
    from .valuefind import capture_files, scan_exact, scan_stats
    files = capture_files(folder=Path(args.save))
    known = _parse_known(args.known)
    if args.exact is not None:
        rows = scan_exact(files, args.exact, known_stat=args.stat or "")
    else:
        rows = scan_stats(files, known)
    if args.out:
        Path(args.out).write_text(json.dumps(rows, indent=2))
    _print_table(rows, args.limit)
    print(f"{len(rows)} candidate(s)")
    return 0


def cmd_diff_saves(args):
    from .valuefind import capture_files, scan_diff
    rows = scan_diff(capture_files(folder=Path(args.old)), capture_files(folder=Path(args.new)))
    if args.out:
        Path(args.out).write_text(json.dumps(rows, indent=2))
    _print_table(rows, args.limit)
    print(f"{len(rows)} changed candidate(s)")
    return 0


def cmd_auto_recipe(args):
    from .valuefind import (candidates_to_recipes, capture_files, discover_checksums,
                            pick_top_per_stat, scan_diff_multi, scan_exact, scan_stats)
    files = capture_files(folder=Path(args.save))
    known = _parse_known(args.known)
    checksums = None
    if args.multi:
        snap_dirs = [args.save] + [s.strip() for s in args.multi.split(",") if s.strip()]
        snaps = [capture_files(folder=Path(d)) for d in snap_dirs]
        deltas = None
        if args.delta:
            deltas = [float(x) if x.strip() not in ("", "?") else None for x in args.delta.split(",")]
        found = scan_diff_multi(snaps, expected_deltas=deltas)
        picked = pick_top_per_stat(found) or found[:1]
        if args.stat:
            picked = [c for c in picked if c.get("stat") == args.stat] or picked
        discs = discover_checksums(snaps)
        if discs:
            checksums = {d["file"]: d for d in discs}
            print(f"checksum(s) discovered: {[(d['file'], d['offset'], d['type']) for d in discs]}")
    elif args.exact is not None:
        picked = pick_top_per_stat(scan_exact(files, args.exact, known_stat=args.stat or "")) or \
            scan_exact(files, args.exact, known_stat=args.stat or "")[:1]
    else:
        picked = pick_top_per_stat(scan_stats(files, known))
        if args.stat:
            picked = [c for c in picked if c.get("stat") == args.stat] or picked[:1]
    if not picked:
        print("no candidates found; try --exact with a value you can see in game", file=sys.stderr)
        return 2
    recipes = candidates_to_recipes(picked, args.title_id, checksums=checksums)
    out_dir = Path(args.out)
    out_dir.mkdir(parents=True, exist_ok=True)
    for r in recipes:
        suffix = "" if len(recipes) == 1 else "-" + Path(r["file"]).stem.lower().replace(" ", "_")
        dest = out_dir / f"{args.title_id}{suffix}.json"
        dest.write_text(json.dumps(r, indent=2) + "\n")
        print(f"wrote {dest} ({len(r['fields'])} fields, file={r['file']})")
    return 0


def cmd_diff_multi(args):
    from .valuefind import capture_files, scan_diff_multi
    snaps = [capture_files(folder=Path(d)) for d in args.folders]
    deltas = None
    if args.delta:
        deltas = [float(x) if x.strip() not in ("", "?") else None for x in args.delta.split(",")]
    rows = scan_diff_multi(snaps, expected_deltas=deltas)
    if args.out:
        Path(args.out).write_text(json.dumps(rows, indent=2))
    _print_table(rows, args.limit)
    print(f"{len(rows)} triangulated candidate(s) across {len(snaps)} snapshots")
    return 0


def cmd_find_checksums(args):
    from .valuefind import capture_files, discover_checksums
    snaps = [capture_files(folder=Path(d)) for d in args.folders]
    rows = discover_checksums(snaps)
    if args.out:
        Path(args.out).write_text(json.dumps(rows, indent=2))
    for c in rows:
        print(f"{c['file']} @{c['offset']} {c['type']} len={c['length']} {c['endian']} - {c['note']}")
    print(f"{len(rows)} checksum(s) verified across {len(snaps)} snapshots")
    return 0


def cmd_verify_save(args):
    from .ingest import detect_and_load, find_save_root
    from .verify import verify_files
    p = Path(args.path)
    if p.is_dir():
        files = {f.relative_to(p).as_posix(): f.read_bytes() for f in sorted(p.rglob("*")) if f.is_file()}
        folder = p.name
    else:
        cand = detect_and_load(p.read_bytes(), p.name)
        folder, _parsed, files = find_save_root(cand)
    report = verify_files(files, folder_name=folder)
    print(json.dumps(report, indent=2))
    return 0 if report["ok"] else 2


def cmd_verify_catalog(args):
    from .verify import verify_catalog_dir
    report = verify_catalog_dir(Path(args.catalog))
    print(json.dumps(report, indent=2))
    return 0 if report["installable_count"] == report["total"] or args.allow_noninstallable else 2


def cmd_fetch_ingest(args):
    from .adapters import default_adapters
    from .fetcher import PoliteFetcher
    from .ingest import ingest_bytes_multi
    lay = Layout(Path(args.root))
    fetcher = PoliteFetcher(min_interval=args.interval)
    adapters = {a.name: a for a in default_adapters(fetcher)}
    if args.adapter not in adapters:
        print(f"unknown adapter {args.adapter}; choose from {sorted(adapters)}", file=sys.stderr)
        return 2
    adapter = adapters[args.adapter]
    records = adapter.discover([args.title_id])
    records = [r for r in records if not r.get("title_id") or r["title_id"].upper() == args.title_id.upper()]
    if args.index >= len(records):
        print(f"no record #{args.index} for {args.title_id} from {args.adapter} (found {len(records)})", file=sys.stderr)
        return 2
    rec = records[args.index]
    fetched = adapter.fetch(rec)
    if not fetched.ok:
        print(f"fetch failed: {fetched.error} (HTTP {fetched.status})", file=sys.stderr)
        return 2
    prov = {"author": rec.get("author", ""), "description": rec.get("description", ""),
            "source_url": rec.get("source_url", ""), "adapter": rec["source"],
            "adapter_version": rec.get("adapter_version", "1.0"),
            "link_only": bool(rec.get("link_only", False)),
            "redistributable": not rec.get("link_only", False),
            "title_id": args.title_id, "title": rec.get("title_hint", "")}
    if args.apollo_decrypt:
        prov["apollo_decrypt"] = True
        prov["apollo_games_conf"] = load_games_conf_text(lay.root, args.games_conf)
    manifests = ingest_bytes_multi(fetched.data, Path(rec["file_url"]).name, prov,
                                   lay.db, lay.cold, lay.blobs, lay.publish)
    for m in manifests:
        print(json.dumps({"id": m["id"], "title_id": m["title_id"], "folder": m.get("folder_name", ""),
                          "state": m["decrypt"]["state"], "installable": m.get("installable", False)}, indent=2))
    return 0


def cmd_decrypt_apollo(args):
    from . import pfd as pfd_mod
    from .ingest import detect_and_load, find_save_root
    src = Path(args.path)
    if src.is_dir():
        files = {f.relative_to(src).as_posix(): f.read_bytes() for f in sorted(src.rglob("*")) if f.is_file()}
        folder = src.name
    else:
        cand = detect_and_load(src.read_bytes(), src.name)
        folder, _p, files = find_save_root(cand)
    conf_text = load_games_conf_text(Path(args.out).parent, args.games_conf)
    sections = pfd_mod.parse_games_conf(conf_text)
    files, report = pfd_mod.decrypt_save_files(files, lambda fn: pfd_mod.sfid_candidates(sections, folder, fn))
    files.pop("PARAM.PFD", None)
    if "PARAM.SFO" in files:
        files["PARAM.SFO"] = pfd_mod.unsigned_account(files["PARAM.SFO"])
    dest = Path(args.out) / folder
    for rel, data in sorted(files.items()):
        out = dest / rel
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_bytes(data)
    print(json.dumps({"folder": folder, "decrypted": report["decrypted"], "out": str(dest)}, indent=2))
    return 0


def cmd_webui(args):
    from .webui import generate
    print(json.dumps(generate(Path(args.catalog), Path(args.out)), indent=2))
    return 0


def cmd_linkcheck(args):
    from .linkcheck import check_catalog_sources
    report = check_catalog_sources(Path(args.catalog))
    if args.out:
        Path(args.out).write_text(json.dumps(report, indent=2))
    for r in report["rows"]:
        print(f"{r['link']['result']:12} installable={r['installable']} {r['title_id']} {r['link']['url'][:90]}")
    print(f"{report['ok_count']}/{report['total']} ok, {report['dead_installable']} dead installable link(s)")
    return 2 if report["dead_installable"] else 0


def cmd_titles_seed(args):
    from .fetcher import PoliteFetcher
    from .titles import fetch_gamedb_titles, write_titles_csv
    titles = fetch_gamedb_titles(PoliteFetcher(min_interval=args.interval, robots=False))
    n = write_titles_csv(titles, Path(args.out))
    print(f"wrote {n} titles to {args.out}")
    return 0


def cmd_gen_key(args):
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
    from cryptography.hazmat.primitives import serialization
    key = Ed25519PrivateKey.generate()
    pem = key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                            serialization.NoEncryption())
    Path(args.out).write_bytes(pem)
    pub = key.public_key().public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw)
    Path(args.out + ".pub.hex").write_text(pub.hex() + "\n")
    print(f"wrote {args.out} (public key hex in {args.out}.pub.hex)")
    return 0


def main(argv=None):
    p = argparse.ArgumentParser(prog="ps5saves", description="PS5SX3 save catalog pipeline")
    sub = p.add_subparsers(dest="cmd", required=True)

    d = sub.add_parser("seed-demo"); d.add_argument("--root", required=True)
    d.add_argument("--out"); d.add_argument("--sign-key"); d.set_defaults(fn=cmd_seed_demo)

    i = sub.add_parser("ingest"); i.add_argument("path"); i.add_argument("--root", required=True)
    i.add_argument("--author", default=""); i.add_argument("--region", default="")
    i.add_argument("--disc-serial", default=""); i.add_argument("--game-version", default="")
    i.add_argument("--description", default=""); i.add_argument("--tags", default="")
    i.add_argument("--source-url", default=""); i.add_argument("--title-id", default="")
    i.add_argument("--decrypt-state", choices=["ready", "needs_decrypt", "protected", "unknown"], default="")
    i.add_argument("--link-only", action="store_true"); i.set_defaults(fn=cmd_ingest)
    i.add_argument("--apollo-decrypt", action="store_true", help="run the Apollo PFD decrypt layer (needs games.conf)")
    i.add_argument("--games-conf", default="", help="local path or URL for apollo-patches PS3/games.conf")

    b = sub.add_parser("build-catalog"); b.add_argument("--root", required=True); b.add_argument("--out", required=True)
    b.add_argument("--titles"); b.add_argument("--sign-key"); b.add_argument("--blocklist")
    b.set_defaults(fn=cmd_build)

    s = sub.add_parser("scrape"); s.add_argument("--root", default="work")
    s.add_argument("--titles"); s.add_argument("--adapter", default="archive-org")
    s.add_argument("--interval", type=float, default=1.0); s.add_argument("--dry-run", action="store_true")
    s.set_defaults(fn=cmd_scrape)

    g = sub.add_parser("gen-key"); g.add_argument("--out", required=True); g.set_defaults(fn=cmd_gen_key)

    sv = sub.add_parser("scan-values", help="find cash/health/... automatically in a save folder")
    sv.add_argument("--save", required=True); sv.add_argument("--exact", type=float)
    sv.add_argument("--stat", default=""); sv.add_argument("--known", action="append")
    sv.add_argument("--out"); sv.add_argument("--limit", type=int, default=50); sv.set_defaults(fn=cmd_scan_values)

    ds = sub.add_parser("diff-saves", help="changed-offset table between two snapshots of a save")
    ds.add_argument("old"); ds.add_argument("new"); ds.add_argument("--out")
    ds.add_argument("--limit", type=int, default=50); ds.set_defaults(fn=cmd_diff_saves)

    ar = sub.add_parser("auto-recipe", help="build a per-game editor recipe from scan candidates")
    ar.add_argument("--save", required=True); ar.add_argument("--title-id", required=True)
    ar.add_argument("--exact", type=float); ar.add_argument("--stat", default="")
    ar.add_argument("--known", action="append"); ar.add_argument("--out", default="recipes")
    ar.set_defaults(fn=cmd_auto_recipe)
    ar.add_argument("--multi", help="comma-separated extra snapshot folders (after --save), triangulated")
    ar.add_argument("--delta", help="known in-game change per transition, comma list (? = any), e.g. 250,-250")

    dm = sub.add_parser("diff-multi", help="triangulated diff across snapshot folders")
    dm.add_argument("folders", nargs="+"); dm.add_argument("--delta")
    dm.add_argument("--out"); dm.add_argument("--limit", type=int, default=50); dm.set_defaults(fn=cmd_diff_multi)

    fc = sub.add_parser("find-checksums", help="discover checksum fields verified across snapshots")
    fc.add_argument("folders", nargs="+"); fc.add_argument("--out"); fc.set_defaults(fn=cmd_find_checksums)

    ts = sub.add_parser("titles-seed", help="fetch the canonical PS3 title list (GameDB) as CSV")
    ts.add_argument("--out", required=True); ts.add_argument("--interval", type=float, default=0.5)
    ts.set_defaults(fn=cmd_titles_seed)

    fi = sub.add_parser("fetch-ingest", help="adapter -> download -> ingest (optionally Apollo-decrypt)")
    fi.add_argument("--root", required=True); fi.add_argument("--adapter", default="apollo-saves")
    fi.add_argument("--title-id", required=True); fi.add_argument("--index", type=int, default=0)
    fi.add_argument("--interval", type=float, default=1.0)
    fi.add_argument("--apollo-decrypt", action="store_true"); fi.add_argument("--games-conf", default="")
    fi.set_defaults(fn=cmd_fetch_ingest)

    da = sub.add_parser("decrypt-apollo", help="decrypt a PFD-protected save folder/zip to a plain folder")
    da.add_argument("path"); da.add_argument("--out", required=True); da.add_argument("--games-conf", default="")
    da.set_defaults(fn=cmd_decrypt_apollo)

    wu = sub.add_parser("webui", help="generate the PS3-theme catalog browser page")
    wu.add_argument("--catalog", required=True); wu.add_argument("--out", required=True)
    wu.set_defaults(fn=cmd_webui)

    lc = sub.add_parser("linkcheck", help="audit catalog source links for dead/captcha walls")
    lc.add_argument("--catalog", required=True); lc.add_argument("--out")
    lc.set_defaults(fn=cmd_linkcheck)

    vs = sub.add_parser("verify-save", help="deep-verify one save folder/zip (RPCS3 listing simulation)")
    vs.add_argument("path"); vs.set_defaults(fn=cmd_verify_save)

    vc = sub.add_parser("verify-catalog", help="audit every blob in a built catalog")
    vc.add_argument("catalog"); vc.add_argument("--allow-noninstallable", action="store_true")
    vc.set_defaults(fn=cmd_verify_catalog)

    args = p.parse_args(argv)
    return args.fn(args)


if __name__ == "__main__":
    raise SystemExit(main())
