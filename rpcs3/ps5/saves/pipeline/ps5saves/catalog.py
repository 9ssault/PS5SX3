"""Catalog index builder.

Input: published manifest.json files (from ingest) + blob store.
Output (deterministic, rebuildable from scratch):
  index.json                  shards + counts, Ed25519-signed (index.json.sig)
  index/<TT>.json             per-title rows (TT = first 2 chars of TITLEID)
  titles/<TITLEID>.json       same rows, full title id key
  index.txt                   shelf line format (parsed dependency-free by
                              shelf_save_index.cpp; documented at its head)
  coverage.json               title coverage table

Blocked hashes (blocklist.json / quarantine) are filtered at build time,
so a takedown never needs a blob rewrite.
"""
from __future__ import annotations

import hashlib
import json
import time
from pathlib import Path

CATALOG_VERSION = 1
INDEX_TXT_HEADER = "PS5SX3-SAVES-INDEX-1"


def _esc(s) -> str:
    return str(s if s is not None else "").replace("\\", "\\\\").replace("\t", "\\t").replace("\n", "\\n").replace("\r", "\\r")


QUALITY_TIER = {"smoke_tested": 0, "community": 1, "static": 2, "unverified": 3}


def quality_of(manifest) -> str:
    if manifest.get("quality"):
        return manifest["quality"]
    methods = {(v.get("method") or "").lower() for v in (manifest.get("verified_on") or []) if isinstance(v, dict)}
    if methods & {"rpcs3-smoke", "smoke", "ps5sx3", "headless-rpcs3"}:
        return "smoke_tested"
    if "community" in methods:
        return "community"
    if manifest.get("verified_on"):
        return "static"
    return "unverified"


def is_installable(manifest) -> bool:
    """Installable = decrypted-ready AND deep verification passed
    (legacy manifests without a verification report keep old behaviour
    only when they also carry no installable=False marker)."""
    if manifest.get("decrypt", {}).get("state") != "ready":
        return False
    if manifest.get("installable") is False:
        return False
    verification = manifest.get("verification")
    if verification is not None and not verification.get("ok", False):
        return False
    return True


def load_manifests(publish_dir: Path, blocklist: set):
    out = []
    for p in sorted(publish_dir.rglob("*.json")):
        try:
            m = json.loads(p.read_text())
        except Exception:
            continue
        if m.get("normalized_sha256") in blocklist or m.get("blob_sha256") in blocklist or m.get("raw_sha256") in blocklist:
            continue
        out.append(m)
    return out


def sign_index(index_path: Path, key_path: Path | None) -> dict:
    """Ed25519-sign index.json. Returns {'signed': bool, 'key_id': str}."""
    if not key_path or not Path(key_path).exists():
        return {"signed": False, "key_id": ""}
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
    from cryptography.hazmat.primitives import serialization
    pem = Path(key_path).read_bytes()
    priv = serialization.load_pem_private_key(pem, password=None)
    sig = priv.sign(index_path.read_bytes())
    Path(str(index_path) + ".sig").write_bytes(sig)
    pub = priv.public_key().public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw)
    return {"signed": True, "key_id": hashlib.sha256(pub).hexdigest()}


def build_catalog(publish_dir: Path, blobs_dir: Path, out_dir: Path,
                  titles=(), blocklist=frozenset(), signing_key: Path | None = None) -> dict:
    manifests = load_manifests(publish_dir, set(blocklist))
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / "index").mkdir(exist_ok=True)
    (out_dir / "titles").mkdir(exist_ok=True)
    (out_dir / "blobs" / "sha256").mkdir(parents=True, exist_ok=True)

    by_title: dict[str, list] = {}
    for m in manifests:
        by_title.setdefault(m.get("title_id", ""), []).append(m)

    shards: dict[str, list] = {}
    for tid, rows in sorted(by_title.items()):
        if not tid:
            continue
        for r in rows:
            r["quality"] = quality_of(r)
        rows_sorted = sorted(rows, key=lambda r: (r["decrypt"]["state"] != "ready",
                                                  QUALITY_TIER.get(quality_of(r), 3),
                                                  -len(r.get("verified_on") or []), r["id"]))
        (out_dir / "titles" / f"{tid}.json").write_text(json.dumps(rows_sorted, indent=2, sort_keys=True))
        shards.setdefault(tid[:2], []).append(
            {"title_id": tid, "count": len(rows_sorted),
             "installable": sum(1 for r in rows_sorted if is_installable(r)),
             "updated_at": max((r.get("source", {}).get("fetched_at", 0) for r in rows_sorted), default=0)})

    for shard, entries in sorted(shards.items()):
        (out_dir / "index" / f"{shard}.json").write_text(
            json.dumps({"shard": shard, "titles": entries}, indent=2, sort_keys=True))

    # content-addressed blobs, copied once, immutable
    for m in manifests:
        sha = m.get("blob_sha256")
        if not sha:
            continue
        src = blobs_dir / sha[:2] / sha
        dst = out_dir / "blobs" / "sha256" / sha[:2] / f"{sha}.zip"
        if src.exists() and not dst.exists():
            dst.parent.mkdir(parents=True, exist_ok=True)
            dst.write_bytes(src.read_bytes())

    index = {
        "catalog_version": CATALOG_VERSION,
        "built_at": int(time.time()),
        "shard_count": len(shards),
        "save_count": len(manifests),
        "installable": sum(1 for m in manifests if is_installable(m)),
        "shards": sorted(shards),
    }
    (out_dir / "index.json").write_text(json.dumps(index, indent=2, sort_keys=True))
    sig_info = sign_index(out_dir / "index.json", signing_key)
    (out_dir / "index.siginfo.json").write_text(json.dumps(sig_info, indent=2, sort_keys=True))

    # shelf line format (tab-separated, backslash-escaped free text)
    lines = [INDEX_TXT_HEADER]
    for m in sorted((m for m in manifests if is_installable(m) and m.get("blob_sha256")),
                    key=lambda r: (r["title_id"], r["id"])):
        cols = [
            m["id"], m["title_id"], m.get("savedata_id", ""), m.get("region", ""),
            m.get("disc_serial", ""), m.get("game_version", ""), m["blob_sha256"],
            f"blobs/sha256/{m['blob_sha256'][:2]}/{m['blob_sha256']}.zip",
            str(m.get("size", 0)), m["decrypt"]["state"],
            "1" if m.get("verified_on") else "0",
            "quality=" + quality_of(m) + ";verified_on=" + ",".join(v.get("build", "") for v in m.get("verified_on") or []),
            _esc(m.get("author", "")), _esc(m.get("title", "")),
            _esc(m.get("description", "")), _esc(",".join(m.get("tags") or [])),
            _esc((m.get("source") or {}).get("url", "")),
        ]
        lines.append("\t".join(cols))
    # Titles from scraped archives can carry undecodable bytes (lone
    # surrogates): sanitise them so the index.txt is valid UTF-8.
    text = "\n".join(lines) + "\n"
    text = text.encode("utf-8", "replace").decode("utf-8")
    (out_dir / "index.txt").write_text(text)

    have = {t: sum(1 for r in rows if is_installable(r)) for t, rows in by_title.items()}
    coverage = {
        "titles_total": len(titles),
        "titles_with_saves": sum(1 for v in have.values() if v > 0),
        "saves_installable": index["installable"],
        "rows": [{"title_id": t, "installable": have.get(t, 0)} for t in titles],
    }
    (out_dir / "coverage.json").write_text(json.dumps(coverage, indent=2, sort_keys=True))
    return index
