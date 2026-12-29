"""Deep save verification: would RPCS3/PS5SX3 actually list and load this?

A pulled save that silently doesn't work is the failure this module
exists to prevent. Checks mirror RPCS3's own enumeration path
(Emu/Cell/Modules/cellSaveData.cpp `get_save_entries` +
Loader/PSF.cpp category gate + cellSysutil `sysutil_check_name_string`):

  * PARAM.SFO parses as PSF (RPCS3 rejects truncated/dup-key files)
  * CATEGORY present and in RPCS3's valid list (its loader clears the
    whole registry otherwise; real saves carry "SD")
  * SAVEDATA_DIRECTORY present and a valid RPCS3 dir name
    (A-Z 0-9 '-' '_' only, first char not '_', fits the 32-byte field)
  * on-disk folder name passes the same check
  * title identity derivable (TITLE_ID key, else SAVEDATA_DIRECTORY[:9])
  * at least one real payload file (not just SFO/icon/artwork)
  * no executables, no case-colliding names (exFAT/USB data roots),
    no trailing dot/space filename traps
  * ICON0.PNG really is a PNG (warn-level if absent)
  * manifest per-file sha256 matches the actual files (when given)
  * PARAM.PFD / high-entropy payloads flagged (state handled by ingest)

`ok` = no critical failures. `rpcs3_would_list` = the enumeration
simulation alone. Reports land in the manifest (`verification`) and
gate catalog installability: a row that fails critical checks is
published for inspection but never listed as installable.
"""
from __future__ import annotations

import hashlib
import math
import re
import zipfile
from pathlib import Path

from . import sfo as sfo_mod

# RPCS3 Loader/PSF.cpp valid categories (load fails outside this set).
VALID_CATEGORIES = {"GD", "DG", "HG", "AM", "AP", "AS", "AT", "AV", "BV", "WT",
                    "HM", "CB", "SF", "2P", "2G", "1P", "PP", "MN", "PE", "2D", "SD", "MS"}
METADATA_NAMES = {"PARAM.SFO", "PARAM.PFD", "ICON0.PNG", "ICON1.PAM", "PIC1.PNG", "SND0.AT3", "MANIFEST.JSON"}
EXEC_EXTS = {".exe", ".dll", ".so", ".dylib", ".elf", ".bat", ".sh", ".com", ".scr", ".msi", ".apk"}
_NAME_RE = re.compile(r"^[A-Z0-9][A-Z0-9_-]*$")


def rpcs3_name_valid(name: str) -> bool:
    """sysutil_check_name_string(dir, 1, CELL_SAVEDATA_DIRNAME_SIZE=32):
    A-Z/0-9/-/_ only, first char not '_', terminated within the field."""
    if not name or len(name) > 31 or name[0] == "_":
        return False
    return bool(_NAME_RE.match(name))


def derive_title_id(parsed, folder_name: str = "") -> str:
    tid = parsed.get_string("TITLE_ID")
    if re.match(r"^[A-Z]{4}\d{5}$", tid or ""):
        return tid
    for cand in (parsed.get_string("SAVEDATA_DIRECTORY"), folder_name):
        head = (cand or "")[:9]
        if re.match(r"^[A-Z]{4}\d{5}$", head):
            return head
    return tid or ""


def _entropy(data: bytes) -> float:
    if not data:
        return 0.0
    counts = [0] * 256
    for b in data:
        counts[b] += 1
    n = len(data)
    return -sum((c / n) * math.log2(c / n) for c in counts if c)


def rpcs3_would_list(files: dict, folder_name: str = ""):
    """(listed, reasons) — simulates RPCS3 get_save_entries skipping."""
    reasons = []
    sfo_bytes = None
    for rel, data in files.items():
        if Path(rel).name == "PARAM.SFO":
            sfo_bytes = data
            break
    if sfo_bytes is None:
        return False, ["no PARAM.SFO"]
    try:
        parsed = sfo_mod.parse(sfo_bytes)
    except sfo_mod.SfoError as e:
        return False, [f"PARAM.SFO does not parse: {e}"]
    cat = parsed.get_string("CATEGORY")
    if cat not in VALID_CATEGORIES:
        reasons.append(f"CATEGORY {cat!r} missing/invalid - RPCS3 PSF loader rejects the SFO")
    dir_name = parsed.get_string("SAVEDATA_DIRECTORY")
    if not rpcs3_name_valid(dir_name):
        reasons.append(f"SAVEDATA_DIRECTORY {dir_name!r} is not a valid RPCS3 dir name")
    if folder_name and not rpcs3_name_valid(folder_name):
        reasons.append(f"folder name {folder_name!r} fails RPCS3 name check (A-Z/0-9/-/_ only)")
    return (not reasons), reasons


def verify_files(files: dict, folder_name: str = "", manifest: dict | None = None) -> dict:
    checks = []

    def add(name, ok, detail="", critical=True):
        checks.append({"name": name, "result": "pass" if ok else ("fail" if critical else "warn"),
                       "detail": detail, "critical": critical})
        return ok

    sfo_rel = next((r for r in files if Path(r).name == "PARAM.SFO"), None)
    parsed = None
    if sfo_rel is None:
        add("sfo_present", False, "no PARAM.SFO in save")
    else:
        try:
            parsed = sfo_mod.parse(files[sfo_rel])
            add("sfo_parse", True, f"{len(parsed.entries)} keys")
        except sfo_mod.SfoError as e:
            add("sfo_parse", False, str(e))

    if parsed is not None:
        tid = derive_title_id(parsed, folder_name)
        add("title_id_derivable", bool(re.match(r"^[A-Z]{4}\d{5}$", tid or "")),
            f"TITLE_ID={parsed.get_string('TITLE_ID')!r} SAVEDATA_DIRECTORY={parsed.get_string('SAVEDATA_DIRECTORY')!r} -> {tid!r}")
        listed, reasons = rpcs3_would_list(files, folder_name)
        add("rpcs3_would_list", listed, "; ".join(reasons))
    else:
        add("title_id_derivable", False, "no parsed SFO")
        add("rpcs3_would_list", False, "no parsed SFO")

    payload = {r: d for r, d in files.items() if Path(r).name.upper() not in METADATA_NAMES}
    add("payload_present", bool(payload), f"{len(payload)} payload file(s)")
    execs = [r for r in files if Path(r).suffix.lower() in EXEC_EXTS]
    add("no_executables", not execs, ", ".join(execs))

    seen = {}
    collisions = []
    for r in files:
        key = r.upper()
        if key in seen and seen[key] != r:
            collisions.append(f"{seen[key]} vs {r}")
        seen[key] = r
    add("no_case_collisions", not collisions, "; ".join(collisions), critical=True)

    traps = [r for r in files if Path(r).name != Path(r).name.rstrip(". ") or len(Path(r).name) > 255]
    add("filename_traps", not traps, ", ".join(traps), critical=False)

    icon = next((d for r, d in files.items() if Path(r).name == "ICON0.PNG"), None)
    if icon is None:
        add("icon_png", True, "no ICON0.PNG (optional)", critical=False)
    else:
        add("icon_png", icon[:8] == b"\x89PNG\r\n\x1a\n", "PNG signature" if icon[:8] == b"\x89PNG\r\n\x1a\n" else "ICON0.PNG is not a PNG", critical=False)

    if "PARAM.PFD" in {Path(r).name for r in files}:
        add("pfd_present", True, "PARAM.PFD present: protected entries may be console-encrypted; ready only with decrypt provenance", critical=False)

    # Entropy smell-test on the largest payload (first 64 KiB sample).
    if payload:
        big = max(payload.items(), key=lambda kv: len(kv[1]))
        ent = _entropy(big[1][:65536])
        if ent > 7.85 and len(big[1]) > 4096:
            add("payload_entropy", False, f"{big[0]} entropy {ent:.2f} bits/byte - looks encrypted/compressed", critical=False)

    if manifest is not None:
        listed_files = {f["path"]: f["sha256"] for f in manifest.get("files", [])}
        mismatched = []
        for rel, data in files.items():
            want = listed_files.get(rel)
            if want is None:
                mismatched.append(f"{rel} not in manifest")
            elif hashlib.sha256(data).hexdigest() != want:
                mismatched.append(f"{rel} sha256 mismatch")
        for rel in listed_files:
            if rel not in files:
                mismatched.append(f"{rel} missing from package")
        add("manifest_hashes", not mismatched, "; ".join(mismatched[:5]))

    critical_fail = [c for c in checks if c["result"] == "fail" and c["critical"]]
    listed, _ = rpcs3_would_list(files, folder_name) if parsed is not None else (False, [])
    return {
        "ok": not critical_fail,
        "rpcs3_would_list": listed,
        "checks": checks,
        "failed": [c["name"] for c in critical_fail],
    }


def verify_package_zip(path) -> dict:
    """Verify a canonical catalog blob: manifest hashes + save checks."""
    path = Path(path)
    report = {"ok": False, "blob": str(path), "checks": []}
    try:
        zf = zipfile.ZipFile(path)
    except Exception as e:
        report["checks"].append({"name": "zip_open", "result": "fail", "detail": str(e), "critical": True})
        return report
    names = [n for n in zf.namelist() if not n.endswith("/")]
    if "manifest.json" not in names:
        report["checks"].append({"name": "manifest_present", "result": "fail", "detail": "no manifest.json at zip root", "critical": True})
        return report
    import json as _json
    manifest = _json.loads(zf.read("manifest.json"))
    folder = manifest.get("folder_name", "")
    files = {}
    for n in names:
        if n == "manifest.json":
            continue
        rel = n[len(folder) + 1:] if folder and n.startswith(folder + "/") else n
        files[rel] = zf.read(n)
    inner = verify_files(files, folder_name=folder, manifest=manifest)
    report.update(inner)
    report["manifest_id"] = manifest.get("id", "")
    report["title_id"] = manifest.get("title_id", "")
    return report


def verify_catalog_dir(catalog_dir) -> dict:
    """Audit every blob a built catalog would serve."""
    catalog_dir = Path(catalog_dir)
    rows = []
    for tj in sorted((catalog_dir / "titles").glob("*.json")):
        import json as _json
        for m in _json.loads(tj.read_text()):
            sha = m.get("blob_sha256")
            if not sha:
                rows.append({"title_id": m.get("title_id", ""), "ok": False, "reason": "no blob (link_only/needs_decrypt row)", "installable": False})
                continue
            blob = catalog_dir / "blobs" / "sha256" / sha[:2] / f"{sha}.zip"
            if not blob.exists():
                rows.append({"title_id": m.get("title_id", ""), "ok": False, "reason": f"blob missing: {blob}", "installable": False})
                continue
            if hashlib.sha256(blob.read_bytes()).hexdigest() != sha:
                rows.append({"title_id": m.get("title_id", ""), "ok": False, "reason": "blob sha256 mismatch vs index", "installable": False})
                continue
            rep = verify_package_zip(blob)
            installable = bool(rep["ok"] and m.get("decrypt", {}).get("state") == "ready")
            rows.append({"title_id": m.get("title_id", ""), "ok": rep["ok"], "installable": installable,
                         "failed": rep.get("failed", []), "rpcs3_would_list": rep.get("rpcs3_would_list", False)})
    return {
        "catalog": str(catalog_dir),
        "rows": rows,
        "total": len(rows),
        "ok_count": sum(1 for r in rows if r["ok"]),
        "installable_count": sum(1 for r in rows if r.get("installable")),
    }
