"""Ingest pipeline: raw bytes -> canonical, verified, catalog-ready save.

Stages (plan section 2.3): sandbox-unpack -> detect container -> identify
via PARAM.SFO -> classify decrypt state -> static verify -> canonicalise
into a content-addressed blob + manifest.json -> dedupe.

Nothing here decrypts foreign signed saves: a raw savedata folder whose
PARAM.SFO parses is `ready` (RPCS3 loads that form); PSU/PSV/rar/7z inputs
are kept verbatim in cold storage and published as `needs_decrypt` so a
future BSD-compatible normaliser can promote them without re-scraping.
"""
from __future__ import annotations

import hashlib
import io
import json
import os
import re
import sqlite3
import time
import zipfile
from dataclasses import dataclass, field
from pathlib import Path

from . import sfo as sfo_mod

SCHEMA_VERSION = 1
TITLE_ID_RE = re.compile(r"^[A-Z]{4}\d{5}$")
MAX_ENTRIES = 512
MAX_UNPACKED = 512 * 1024 * 1024        # 512 MiB
MAX_DEPTH = 3
EXEC_EXTS = {".exe", ".dll", ".so", ".dylib", ".elf", ".bat", ".sh", ".com", ".scr", ".msi", ".apk"}


class IngestError(ValueError):
    pass


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


@dataclass
class Candidate:
    """A save folder extracted in the sandbox: files relpath -> bytes."""
    files: dict = field(default_factory=dict)       # relpath (posix) -> bytes
    container: str = "folder"                        # folder|zip|psu|psv|rar|7z
    root_name: str = ""                              # top folder inside the container


def _safe_rel(name: str) -> str:
    name = name.replace("\\", "/")
    parts = []
    for part in name.split("/"):
        if part in ("", "."):
            continue
        if part == "..":
            raise IngestError(f"zip-slip entry: {name!r}")
        parts.append(part)
    if not parts:
        raise IngestError("empty entry name")
    return "/".join(parts)


def unpack_zip(data: bytes) -> Candidate:
    cand = Candidate(container="zip")
    total = 0
    try:
        zf = zipfile.ZipFile(io.BytesIO(data))
    except zipfile.BadZipFile as e:
        raise IngestError(f"not a zip: {e}") from e
    infos = zf.infolist()
    if len(infos) > MAX_ENTRIES:
        raise IngestError(f"too many entries ({len(infos)} > {MAX_ENTRIES})")
    for info in infos:
        if info.is_dir():
            continue
        rel = _safe_rel(info.filename)
        if Path(rel).suffix.lower() in EXEC_EXTS:
            raise IngestError(f"executable entry rejected: {rel}")
        total += info.file_size
        if total > MAX_UNPACKED:
            raise IngestError("unpacked size cap exceeded")
        cand.files[rel] = zf.read(info)
    return cand


def unpack_nested(data: bytes, depth: int = 0) -> Candidate:
    """Zip-in-zip peels to MAX_DEPTH; anything deeper stays opaque."""
    if depth > MAX_DEPTH:
        raise IngestError("archive nesting too deep")
    cand = unpack_zip(data)
    # If the zip only wraps one inner zip/folder, peel it.
    while len(cand.files) == 1:
        only = next(iter(cand.files))
        if only.lower().endswith(".zip"):
            inner = unpack_zip(cand.files[only])
            inner.root_name = Path(only).stem
            cand = inner
        else:
            break
    return cand


def from_folder(path: Path) -> Candidate:
    cand = Candidate(container="folder", root_name=path.name)
    total = 0
    for p in sorted(path.rglob("*")):
        if p.is_file():
            if p.suffix.lower() in EXEC_EXTS:
                raise IngestError(f"executable refused: {p.name}")
            total += p.stat().st_size
            if total > MAX_UNPACKED:
                raise IngestError("size cap exceeded")
            cand.files[p.relative_to(path).as_posix()] = p.read_bytes()
    return cand


def detect_and_load(data: bytes, name_hint: str = "") -> Candidate:
    """Classify raw bytes by magic/extension, never by caller claim."""
    low = name_hint.lower()
    if data[:2] == b"PK":
        return unpack_nested(data)
    if data[:4] in (b"PSU\x00", b"\x00PSU") or low.endswith(".psu"):
        c = Candidate(container="psu"); c.files["__raw_psu__"] = data; return c
    if data[:4] == b"\x00PSV" or low.endswith(".psv"):
        c = Candidate(container="psv"); c.files["__raw_psv__"] = data; return c
    if data[:4] == b"Rar!":
        c = Candidate(container="rar"); c.files["__raw_rar__"] = data; return c
    if data[:6] == b"7z\xbc\xaf\x27\x1c":
        c = Candidate(container="7z"); c.files["__raw_7z__"] = data; return c
    raise IngestError("unrecognised container (not zip/psu/psv/rar/7z)")


def find_save_root(cand: Candidate):
    """Locate PARAM.SFO. Returns (root_prefix, sfo, file_map_under_root)."""
    hits = [p for p in cand.files if Path(p).name == "PARAM.SFO"]
    if not hits:
        raise IngestError("no PARAM.SFO in container")
    # Multi-folder packs exist (Apollo DiRT 3 ships PROFILE + GHOST):
    # the main save is the root with the largest payload, not the
    # alphabetically first.
    def _root_size(sfo_p):
        root = sfo_p.rsplit("/", 1)[0] + "/" if "/" in sfo_p else ""
        return sum(len(d) for p, d in cand.files.items() if p.startswith(root))
    hits.sort(key=lambda p: (-_root_size(p), p.count("/"), p))
    sfo_path = hits[0]
    root = sfo_path.rsplit("/", 1)[0] + "/" if "/" in sfo_path else ""
    parsed = sfo_mod.parse(cand.files[sfo_path])      # raises SfoError -> caller quarantines
    files = {p[len(root):]: data for p, data in sorted(cand.files.items()) if p.startswith(root)}
    if root and root.count("/") == 1:
        sibling_roots = {h.rsplit("/", 1)[0] + "/" for h in hits if "/" in h}
        for p, data in cand.files.items():            # stray files beside the save folder: refuse clutter,
            if p.startswith(root) or p.endswith("/"):  # sibling save folders (Apollo PROFILE+GHOST packs) are tolerated
                continue
            if any(p.startswith(r) for r in sibling_roots):
                continue
            raise IngestError(f"file outside save folder: {p}")
    return root.rstrip("/"), parsed, files


def normalized_hash(files: dict) -> str:
    h = hashlib.sha256()
    for rel in sorted(files):
        h.update(rel.encode())
        h.update(b"\x00")
        h.update(hashlib.sha256(files[rel]).digest())
        h.update(b"\n")
    return h.hexdigest()


REGION_PREFIXES = {   # disc/title-id prefix -> region (PSDevWiki TITLE_ID table, SerialStation)
    "BLUS": "US", "BCUS": "US", "BCUD": "US", "NPUB": "US",
    "BLES": "EU", "BCES": "EU", "BCED": "EU", "BLED": "EU", "NPEB": "EU",
    "BLJM": "JP", "BLJS": "JP", "BCJM": "JP", "BCJS": "JP", "BLJB": "JP",
    "BLKS": "KR", "BCKS": "KR",
    "BLAS": "AS", "BCAS": "AS",
}


def region_from_title_id(title_id: str) -> str:
    return REGION_PREFIXES.get((title_id or "")[:4].upper(), "")


def quality_of(verified_on) -> str:
    """Catalog quality tier from how a save was actually verified."""
    methods = {(v.get("method") or "").lower() for v in (verified_on or []) if isinstance(v, dict)}
    if methods & {"rpcs3-smoke", "smoke", "ps5sx3", "headless-rpcs3"}:
        return "smoke_tested"
    if "community" in methods:
        return "community"
    if verified_on:
        return "static"
    return "unverified"


def _safe_folder_name(name: str) -> str:
    name = (name or "").replace("\\", "/").strip("/")
    if not name or name in (".", "..") or "/" in name or len(name) > 64:
        return ""
    return name


HARD_VERIFY_FAILS = {"sfo_present", "sfo_parse", "title_id_derivable", "payload_present",
                     "no_executables", "no_case_collisions", "manifest_hashes"}


def build_manifest(cand: Candidate, files: dict, parsed, provenance: dict, root_name: str = "") -> dict:
    from .verify import derive_title_id, verify_files
    # Real PS3 saves carry no TITLE_ID key (Apollo corpus-verified):
    # identity is SAVEDATA_DIRECTORY[:9], then the folder name.
    title_id = derive_title_id(parsed, root_name)
    if not TITLE_ID_RE.match(title_id or ""):
        raise IngestError(f"no derivable TITLE_ID in PARAM.SFO (TITLE_ID={parsed.get_string('TITLE_ID')!r}, "
                          f"SAVEDATA_DIRECTORY={parsed.get_string('SAVEDATA_DIRECTORY')!r})")
    files_meta = [{"path": rel, "size": len(data), "sha256": sha256_bytes(data)}
                  for rel, data in sorted(files.items())]
    # Folder the game expects on disk: SAVEDATA_DIRECTORY in the SFO wins
    # (Apollo/RPCS3 both key off it), then the container's folder name,
    # then the canonical <TITLEID>-<SAVEDATA_ID>.
    folder_name = (_safe_folder_name(parsed.get_string("SAVEDATA_DIRECTORY"))
                   or _safe_folder_name(root_name)
                   or (f"{title_id}-{parsed.savedata_id}" if parsed.savedata_id else title_id))
    pfd_present = "PARAM.PFD" in files
    # The PFD entry table is authoritative for what is encrypted
    # (apollo-patcher): a PFD listing only PARAM.SFO means payloads are
    # already plaintext; protected payload entries mean AES-wrapped
    # per file until an Apollo/BSD decrypt step promotes them.
    pfd_protected = []
    pfd_parsed = False
    if pfd_present:
        from .pfd import parse_entry_names
        pfd_protected, pfd_parsed = parse_entry_names(files["PARAM.PFD"])
    if provenance.get("decrypt_state"):
        decrypt_state = provenance["decrypt_state"]
    elif pfd_present and (not pfd_parsed or pfd_protected):
        decrypt_state = "needs_decrypt"
    else:
        decrypt_state = "ready"
    protected_markers = sorted(k[1:] for k in parsed.entries if k.startswith("*"))
    verified_on = provenance.get("verified_on", [])
    manifest = {
        "schema_version": SCHEMA_VERSION,
        "id": normalized_hash(files)[:32],
        "title": parsed.title,
        "title_id": title_id,
        "savedata_id": parsed.savedata_id,
        "folder_name": folder_name,
        "pfd_present": pfd_present,
        "pfd_protected": pfd_protected,
        "protected_files_marked": protected_markers,
        "region": provenance.get("region", "") or region_from_title_id(title_id),
        "disc_serial": provenance.get("disc_serial", "") or title_id,
        "game_version": provenance.get("game_version", parsed.get_string("APP_VERSION") or parsed.get_string("VERSION")),
        "author": provenance.get("author", ""),
        "description": provenance.get("description", ""),
        "tags": provenance.get("tags", []),
        "source": {
            "url": provenance.get("source_url", ""),
            "fetched_at": provenance.get("fetched_at", int(time.time())),
            "adapter": provenance.get("adapter", "local-import"),
            "adapter_version": provenance.get("adapter_version", "1.0"),
        },
        "rights": {
            "redistributable": provenance.get("redistributable", True),
            "license": provenance.get("license", ""),
            "link_only": provenance.get("link_only", False),
        },
        "decrypt": {
            "state": decrypt_state,
            "tool": provenance.get("decrypt_tool", ""),
            "tool_version": provenance.get("tool_version", ""),
            "profile": provenance.get("profile", ""),
            "container": cand.container,
            "note": ("PARAM.PFD protects: " + ", ".join(pfd_protected) + " (needs Apollo/BSD decrypt)"
                     if decrypt_state == "needs_decrypt" and pfd_protected else
                     "PARAM.PFD present but lists no payload entries: payloads are plaintext"
                     if pfd_present and decrypt_state == "ready" else ""),
        },
        "quality": quality_of(verified_on),
        "subtitle": parsed.get_string("SUB_TITLE") or parsed.get_string("SUBTITLE"),
        "verified_on": verified_on,
        "files": files_meta,
        "icon": "ICON0.PNG" if "ICON0.PNG" in files else "",
        "size": sum(f["size"] for f in files_meta),
        "normalized_sha256": normalized_hash(files),
    }
    # Deep verification gate (verify.py): hard failures quarantine the
    # save outright; RPCS3-listing failures publish inspectable but
    # installable=False, and the catalog builder excludes them from
    # the installable index. A pulled save must work - or say why not.
    report = verify_files(files, folder_name=folder_name, manifest=manifest)
    manifest["verification"] = report
    hard = [f for f in report["failed"] if f in HARD_VERIFY_FAILS]
    if hard:
        raise IngestError(f"verification failed ({', '.join(hard)}): "
                          + "; ".join(c["detail"] for c in report["checks"] if c["name"] in hard))
    manifest["installable"] = bool(report["ok"] and decrypt_state == "ready")
    return manifest


def package_blob(files: dict, manifest: dict) -> bytes:
    """Canonical package: manifest.json + the save folder (under its real
    folder_name, so multi-slot/profile saves keep the directory the game
    looks for) at the zip root. The shelf installer skips manifest.json."""
    prefix = _safe_folder_name(manifest.get("folder_name", ""))
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("manifest.json", json.dumps(manifest, indent=2, sort_keys=True).encode())
        for rel, data in sorted(files.items()):
            zf.writestr(f"{prefix}/{rel}" if prefix else rel, data)
    return buf.getvalue()


class PipelineDB:
    """SQLite job queue + store. Idempotent per URL and per raw sha256."""

    def __init__(self, path: Path):
        path.parent.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(path)
        self.db.executescript("""
        CREATE TABLE IF NOT EXISTS jobs(
          id INTEGER PRIMARY KEY, source TEXT, url TEXT UNIQUE, title_hint TEXT,
          status TEXT DEFAULT 'queued', attempts INTEGER DEFAULT 0, last_error TEXT,
          created_at INTEGER, updated_at INTEGER);
        CREATE TABLE IF NOT EXISTS raw_blobs(
          sha256 TEXT PRIMARY KEY, path TEXT, source_url TEXT, size INTEGER, fetched_at INTEGER);
        CREATE TABLE IF NOT EXISTS saves(
          id TEXT PRIMARY KEY, normalized_sha256 TEXT UNIQUE, title_id TEXT, title TEXT,
          decrypt_state TEXT, manifest_json TEXT, blob_sha256 TEXT, published_at INTEGER);
        CREATE TABLE IF NOT EXISTS quarantine(
          sha256 TEXT PRIMARY KEY, reason TEXT, at INTEGER);
        """)
        self.db.commit()

    def enqueue(self, source, url, title_hint=""):
        now = int(time.time())
        self.db.execute("INSERT OR IGNORE INTO jobs(source,url,title_hint,created_at,updated_at) VALUES(?,?,?,?,?)",
                        (source, url, title_hint, now, now))
        self.db.commit()

    def store_raw(self, data: bytes, cold_dir: Path, source_url=""):
        sha = sha256_bytes(data)
        dest = cold_dir / sha[:2] / sha
        if not dest.exists():
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_bytes(data)
        self.db.execute("INSERT OR IGNORE INTO raw_blobs VALUES(?,?,?,?,?)",
                        (sha, str(dest), source_url, len(data), int(time.time())))
        self.db.commit()
        return sha

    def quarantine(self, sha, reason):
        self.db.execute("INSERT OR REPLACE INTO quarantine VALUES(?,?,?)", (sha, reason, int(time.time())))
        self.db.commit()

    def blocked(self, sha) -> bool:
        return self.db.execute("SELECT 1 FROM quarantine WHERE sha256=?", (sha,)).fetchone() is not None

    def save_manifest(self, manifest, blob_sha):
        self.db.execute(
            "INSERT OR IGNORE INTO saves VALUES(?,?,?,?,?,?,?,?)",
            (manifest["id"], manifest["normalized_sha256"], manifest["title_id"], manifest["title"],
             manifest["decrypt"]["state"], json.dumps(manifest, sort_keys=True), blob_sha, int(time.time())))
        self.db.commit()

    def all_manifests(self):
        return [json.loads(r[0]) for r in self.db.execute("SELECT manifest_json FROM saves ORDER BY title_id, id")]

    def coverage(self, titles):
        have = {r[0]: r[1] for r in self.db.execute(
            "SELECT title_id, SUM(decrypt_state='ready') FROM saves GROUP BY title_id")}
        rows = []
        for t in titles:
            rows.append({"title_id": t, "installable": have.get(t, 0)})
        return rows


def ingest_bytes(data: bytes, name_hint: str, provenance: dict, db: PipelineDB,
                 cold: Path, blobs: Path, publish: Path) -> dict:
    """Full per-record pipeline. Returns the published manifest (or a
    needs_decrypt manifest for opaque containers). Raises IngestError."""
    raw_sha = db.store_raw(data, cold, provenance.get("source_url", ""))
    if db.blocked(raw_sha):
        raise IngestError("blocklisted")
    cand = detect_and_load(data, name_hint)
    if cand.container in ("psu", "psv", "rar", "7z"):
        prov = dict(provenance, decrypt_state="needs_decrypt")
        manifest = {
            "schema_version": SCHEMA_VERSION,
            "id": sha256_bytes(data)[:32],
            "title": provenance.get("title", ""), "title_id": provenance.get("title_id", ""),
            "savedata_id": provenance.get("savedata_id", ""), "region": provenance.get("region", ""),
            "disc_serial": provenance.get("disc_serial", ""), "game_version": provenance.get("game_version", ""),
            "author": provenance.get("author", ""), "description": provenance.get("description", ""),
            "tags": provenance.get("tags", []),
            "source": {"url": provenance.get("source_url", ""), "fetched_at": int(time.time()),
                       "adapter": provenance.get("adapter", "local-import"), "adapter_version": "1.0"},
            "rights": {"redistributable": provenance.get("redistributable", True),
                       "license": provenance.get("license", ""), "link_only": provenance.get("link_only", False)},
            "decrypt": {"state": "needs_decrypt", "tool": "", "tool_version": "", "profile": "", "container": cand.container},
            "quality": "unverified", "folder_name": provenance.get("folder_name", ""),
            "verified_on": [], "files": [], "icon": "", "size": len(data),
            "normalized_sha256": sha256_bytes(data), "raw_sha256": raw_sha,
        }
        if manifest["title_id"]:
            manifest["region"] = manifest["region"] or region_from_title_id(manifest["title_id"])
            manifest["disc_serial"] = manifest["disc_serial"] or manifest["title_id"]
            pub_dir = publish / manifest["title_id"]
            pub_dir.mkdir(parents=True, exist_ok=True)
            (pub_dir / f"{manifest['id']}.json").write_text(json.dumps(manifest, indent=2, sort_keys=True))
        db.save_manifest(manifest, raw_sha)
        return manifest
    root_name, parsed, files = find_save_root(cand)
    if provenance.get("apollo_decrypt") and "PARAM.PFD" in files:
        # Apollo layer (ps5saves/pfd.py): decrypt PFD-protected payloads
        # (hash[0] + roundtrip verified per file), drop the PFD and
        # unsigned the account bindings - the RPCS3-ready form Apollo
        # itself produces in dev_hdd0/tmp/apollo.
        from . import pfd as pfd_mod
        protected, parsed_ok = pfd_mod.parse_entry_names(files["PARAM.PFD"])
        if parsed_ok and protected:
            conf = provenance.get("apollo_games_conf")
            sections = pfd_mod.parse_games_conf(conf) if conf else []
            directory = root_name or parsed.get_string("SAVEDATA_DIRECTORY")
            files, dreport = pfd_mod.decrypt_save_files(
                files, lambda fn: pfd_mod.sfid_candidates(sections, directory, fn))
            files.pop("PARAM.PFD", None)
            if "PARAM.SFO" in files:
                files["PARAM.SFO"] = pfd_mod.unsigned_account(files["PARAM.SFO"])
            parsed = sfo_mod.parse(files["PARAM.SFO"])
            provenance = dict(provenance, decrypt_state="ready",
                              decrypt_tool="apollo-pfd (python port of apollo-patcher pfd_savedata)",
                              profile=f"decrypted {len(dreport['decrypted'])} PFD-protected file(s)")
    manifest = build_manifest(cand, files, parsed, provenance, root_name=root_name)
    blob = package_blob(files, manifest)
    blob_sha = sha256_bytes(blob)
    blob_dir = blobs / blob_sha[:2]
    blob_dir.mkdir(parents=True, exist_ok=True)
    blob_path = blob_dir / blob_sha
    if not blob_path.exists():
        blob_path.write_bytes(blob)
    manifest["blob_sha256"] = blob_sha
    manifest["blob"] = f"blobs/sha256/{blob_sha[:2]}/{blob_sha}.zip"
    pub_dir = publish / manifest["title_id"]
    pub_dir.mkdir(parents=True, exist_ok=True)
    (pub_dir / f"{manifest['id']}.json").write_text(json.dumps(manifest, indent=2, sort_keys=True))
    db.save_manifest(manifest, blob_sha)
    return manifest


def ingest_bytes_multi(data: bytes, name_hint: str, provenance: dict, db: PipelineDB,
                       cold: Path, blobs: Path, publish: Path):
    """Multi-folder packs (Apollo PROFILE+GHOST): ingest each save root
    as its own manifest, largest payload first."""
    cand = detect_and_load(data, name_hint)
    if cand.container != "zip":
        return [ingest_bytes(data, name_hint, provenance, db, cold, blobs, publish)]
    roots = {}
    for rel in cand.files:
        if Path(rel).name == "PARAM.SFO" and "/" in rel:
            roots.setdefault(rel.rsplit("/", 1)[0], []).append(rel)
    if len(roots) <= 1:
        return [ingest_bytes(data, name_hint, provenance, db, cold, blobs, publish)]
    out = []
    ordered = sorted(roots, key=lambda r: -sum(len(d) for p, d in cand.files.items() if p.startswith(r + "/")))
    for r in ordered[:200]:
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
            for rel, b in sorted(cand.files.items()):
                if rel.startswith(r + "/"):
                    zf.writestr(rel, b)
        try:
            out.append(ingest_bytes(buf.getvalue(), f"{r}.zip", provenance, db, cold, blobs, publish))
        except Exception as e:                  # one bad save in a pack must not sink the rest
            db.quarantine(sha256_bytes(buf.getvalue()), f"{r}: {e}")
    return out


def ingest_path(path: Path, provenance: dict, db: PipelineDB, cold: Path, blobs: Path, publish: Path) -> dict:
    path = Path(path)
    if path.is_dir():
        cand = from_folder(path)
        data = io.BytesIO()
        with zipfile.ZipFile(data, "w", zipfile.ZIP_DEFLATED) as zf:
            for rel, b in sorted(cand.files.items()):
                zf.writestr(f"{path.name}/{rel}", b)
        return ingest_bytes(data.getvalue(), path.name + ".zip", provenance, db, cold, blobs, publish)
    return ingest_bytes(path.read_bytes(), path.name, provenance, db, cold, blobs, publish)
