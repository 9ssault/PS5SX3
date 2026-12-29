"""Automatic save-value finder (mirror of shelf_save_scanner.cpp).

Three ways in, cheapest first:

1. **Exact value** - "my cash is 5000": scan every integer/float encoding
   of 5000 (both endians) in every payload file. Aligned hits rank first.
2. **Snapshot diff** - save, change one thing in game, save again: the
   changed offsets are the small table; classify old -> new per type.
3. **Stat heuristics** - no numbers known: score every plausible value
   as cash / health / stamina / level / xp / score / ammo, with a big
   bonus for current+max adjacent pairs (health 73 beside max 100).

Confirmed candidates become editor recipes (`candidates_to_recipes`):
that is how a per-game table is born - find once, then the game gets a
named form ("Cash", "Health") forever after, no more scanning.

Payload files only: PARAM.SFO / PARAM.PFD / ICON0.PNG are never scanned
(they are metadata/integrity, not game state). Confidence is a ranking
score, not a claim: only exact-known and diff-confirmed hits are sure.
"""
from __future__ import annotations

import math
import struct

TYPES = {          # name -> (struct fmt, size)
    "u8": ("B", 1), "u16": ("H", 2), "u32": ("I", 4), "u64": ("Q", 8),
    "i32": ("i", 4), "f32": ("f", 4), "f64": ("d", 8),
}
EXCLUDE_NAMES = {"PARAM.SFO", "PARAM.PFD", "ICON0.PNG", "MANIFEST.JSON"}
STAT_LABELS = {"cash": "Cash", "health": "Health", "max_health": "Max health",
               "stamina": "Stamina", "mana": "Mana", "level": "Level",
               "xp": "XP", "score": "Score", "ammo": "Ammo"}


def _decode(data: bytes, off: int, typ: str, endian: str):
    fmt, size = TYPES[typ]
    if off + size > len(data):
        return None
    return struct.unpack_from(("<" if endian == "little" else ">") + fmt, data, off)[0]


def _encode(value, typ: str, endian: str) -> bytes:
    fmt, _ = TYPES[typ]
    if typ.startswith("u") or typ == "i32":
        value = int(value)
    return struct.pack(("<" if endian == "little" else ">") + fmt, value)


def _payload_files(files: dict):
    return {k: v for k, v in files.items()
            if k.rsplit("/", 1)[-1].upper() not in EXCLUDE_NAMES}


def _score_exact(matched_known: bool, typ: str, off: int) -> float:
    size = TYPES[typ][1]
    s = 0.97 if matched_known else 0.85
    if off % size == 0:
        s += 0.05
    if typ in ("u32", "f32"):
        s += 0.02
    return min(s, 0.99)


def scan_exact(files: dict, value, types=("u8", "u16", "u32", "u64", "i32", "f32", "f64"),
               both_endian=True, known_stat: str = ""):
    """Every offset encoding `value` exactly, ranked. Integer values are
    matched as integers (5000.0 from the UI still finds u32 5000)."""
    out = []
    is_int = float(value) == int(float(value))
    for rel, data in sorted(_payload_files(files).items()):
        for typ in types:
            fmt, size = TYPES[typ]
            if size == 1 and typ != "u8":
                continue
            for endian in ("little", "big") if (both_endian and size > 1) else ("little",):
                try:
                    want = _encode(int(value) if (is_int and not typ.startswith("f")) else float(value), typ, endian)
                except (struct.error, OverflowError):
                    continue
                start = 0
                while True:
                    i = data.find(want, start)
                    if i < 0:
                        break
                    out.append({
                        "file": rel, "offset": i, "type": typ, "endian": endian,
                        "value": float(value), "previous": None,
                        "stat": known_stat or _guess_stat(typ, float(value))[0],
                        "confidence": _score_exact(bool(known_stat), typ, i),
                        "note": "exact value match",
                    })
                    start = i + 1
    out.sort(key=lambda c: (-c["confidence"], c["file"], c["offset"]))
    return out


def _guess_stat(typ: str, v: float):
    """(stat, base confidence) from a lone decoded value. 0.0 = implausible."""
    if v is None or (isinstance(v, float) and (math.isnan(v) or math.isinf(v))) or v == 0:
        return "", 0.0
    is_f = typ.startswith("f")
    iv = int(v) if float(v) == int(float(v)) else None
    if is_f:
        if 0 < v <= 100000 and float(v) == int(v):
            return "health", 0.35
        if 1e6 <= v <= 1e12:
            return "score", 0.30
        if 0 < v <= 100 and v != int(v):
            return "health", 0.30      # fractional health pools are common
        return "", 0.0
    if 1 <= v <= 100:
        return "level", 0.30
    if 10 <= v <= 999999999 and iv is not None and iv % 5 == 0:
        return "cash", 0.40
    if 100 <= v <= 999999999:
        return "cash", 0.30
    if 1 <= v <= 9999:
        return "ammo", 0.25
    if v >= 10000:
        return "xp", 0.30
    return "", 0.0


def _pair_bonus(files, cand):
    """Adjacent same-type (current, max) pair: health/stamina/mana shape."""
    data = files[cand["file"]]
    return _decode(data, cand["offset"] + TYPES[cand["type"]][1], cand["type"], cand["endian"])


def scan_diff(old_files: dict, new_files: dict, types=("u8", "u16", "u32", "i32", "f32", "f64")):
    """Changed-offset table between two snapshots of the same save."""
    out = []
    for rel in sorted(set(_payload_files(old_files)) & set(_payload_files(new_files))):
        old, new = old_files[rel], new_files[rel]
        if len(old) != len(new):
            continue                      # reshaped file: diff is noise, exact/known scan instead
        changed = [i for i in range(len(old)) if old[i] != new[i]]
        if not changed:
            continue
        seen = set()
        for typ in types:
            size = TYPES[typ][1]
            for endian in ("little", "big") if size > 1 else ("little",):
                for i in changed:
                    off = i - (i % size) if size > 1 else i    # aligned interpretation first
                    for base in {off, i}:
                        key = (base, typ, endian)
                        if key in seen or base + size > len(new):
                            continue
                        ov, nv = _decode(old, base, typ, endian), _decode(new, base, typ, endian)
                        if ov is None or nv is None or ov == nv:
                            continue
                        if isinstance(nv, float) and (math.isnan(nv) or math.isinf(nv)):
                            continue
                        seen.add(key)
                        stat, conf = _guess_stat(typ, float(nv))
                        conf = max(conf, 0.55 if base % size == 0 else 0.4)
                        out.append({
                            "file": rel, "offset": base, "type": typ, "endian": endian,
                            "value": float(nv), "previous": float(ov), "stat": stat,
                            "confidence": min(conf, 0.95),
                            "note": f"changed {ov!r} -> {nv!r}",
                        })
    out.sort(key=lambda c: (-c["confidence"], c["file"], c["offset"]))
    return out


def scan_stats(files: dict, known: dict | None = None, types=("u16", "u32", "i32", "f32"),
               max_results: int = 2000):
    """Heuristic big-table scan. `known` = {stat: value} the player can
    read off the screen (cash/health/...); exact hits jump the queue."""
    known = {k.lower(): float(v) for k, v in (known or {}).items()}
    payload = _payload_files(files)
    by_key = {}
    for rel, data in sorted(payload.items()):
        if len(data) > 64 * 1024 * 1024:
            continue
        for typ in types:
            size = TYPES[typ][1]
            for endian in ("little", "big"):
                step = size
                for off in range(0, len(data) - size + 1, step):
                    v = _decode(data, off, typ, endian)
                    if v is None or v == 0:
                        continue
                    if isinstance(v, float) and (math.isnan(v) or math.isinf(v)):
                        continue
                    stat, conf = _guess_stat(typ, float(v))
                    if conf <= 0:
                        continue
                    for kstat, kval in known.items():
                        if float(v) == kval:
                            stat, conf = kstat, 0.98
                            break
                    if conf <= 0:
                        continue
                    by_key[(rel, off, typ, endian)] = {
                        "file": rel, "offset": off, "type": typ, "endian": endian,
                        "value": float(v), "previous": None, "stat": stat,
                        "confidence": conf, "note": "heuristic",
                    }
    # Pair pass: (current, max) sitting side by side is the loudest signal.
    for cand in list(by_key.values()):
        nxt = _pair_bonus(payload, cand)
        if nxt is None or cand["stat"] in ("xp", "score", "level", "cash"):
            continue
        try:
            cur, mx = float(cand["value"]), float(nxt)
        except (TypeError, ValueError):
            continue
        if 0 < cur <= mx <= 1_000_000 and mx == int(mx):
            cand["stat"], cand["confidence"], cand["note"] = ("health" if cand["stat"] != "stamina" else "stamina"), max(cand["confidence"], 0.8), f"pair current/max {cur:g}/{mx:g} next door"
            key2 = (cand["file"], cand["offset"] + TYPES[cand["type"]][1], cand["type"], cand["endian"])
            if key2 not in by_key:
                by_key[key2] = {
                    "file": cand["file"], "offset": key2[1], "type": cand["type"], "endian": cand["endian"],
                    "value": mx, "previous": None, "stat": "max_health",
                    "confidence": 0.8, "note": f"pair max for {cur:g} before it",
                }
            else:
                # The max slot usually already guessed as its own "health";
                # the pair evidence relabels it.
                by_key[key2]["stat"] = "max_health"
                by_key[key2]["confidence"] = max(by_key[key2]["confidence"], 0.8)
                by_key[key2]["note"] = f"pair max for {cur:g} before it"
    out = sorted(by_key.values(), key=lambda c: (-c["confidence"], c["file"], c["offset"]))
    return out[:max_results]


def capture_files(root: dict | None = None, folder=None):
    """Snapshot: folder (path) -> {relpath: bytes}, payload files only."""
    if folder is None:
        return dict(root or {})
    from pathlib import Path
    folder = Path(folder)
    files = {}
    for p in sorted(folder.rglob("*")):
        if p.is_file():
            rel = p.relative_to(folder).as_posix()
            if rel.rsplit("/", 1)[-1].upper() not in EXCLUDE_NAMES:
                files[rel] = p.read_bytes()
    return files


def apply_value(data: bytes, cand: dict, value) -> bytes:
    buf = bytearray(data)
    enc = _encode(value, cand["type"], cand["endian"])
    off = cand["offset"]
    if off + len(enc) > len(buf):
        raise ValueError("candidate runs past end of file")
    buf[off:off + len(enc)] = enc
    return bytes(buf)


def guess_label(cand: dict) -> str:
    stat = cand.get("stat") or ""
    return STAT_LABELS.get(stat, stat.title() if stat else "Value")


def scan_between(files: dict, low: float, high: float, types=("f32", "f64"), known_stat: str = ""):
    """Values in [low, high] - for on-screen numbers that are displayed
    rounded (87 shown could be 86.5..87.5 as f32) or bars with no digits.
    Float types only by default; aligned hits rank above unaligned."""
    out = []
    for rel, data in sorted(_payload_files(files).items()):
        for typ in types:
            size = TYPES[typ][1]
            for endian in ("little", "big"):
                for off in range(0, len(data) - size + 1):
                    v = _decode(data, off, typ, endian)
                    if v is None or not (low <= float(v) <= high):
                        continue
                    if isinstance(v, float) and (math.isnan(v) or math.isinf(v)):
                        continue
                    stat, _c = _guess_stat(typ, float(v))
                    aligned = off % size == 0
                    out.append({
                        "file": rel, "offset": off, "type": typ, "endian": endian,
                    "value": float(v), "previous": None,
                    "stat": known_stat or stat,
                    "confidence": 0.9 if aligned else 0.75,
                    "note": f"in displayed range {low:g}..{high:g}",
                })
    out.sort(key=lambda c: (-c["confidence"], c["file"], c["offset"]))
    return out


def scan_diff_multi(snapshots, expected_deltas=None, stable_pairs=(),
                    types=("u8", "u16", "u32", "i32", "f32", "f64")):
    """Triangulated diff: a candidate must change in EVERY transition
    between consecutive snapshots (Cheat Engine's changed/increased
    narrowing, plus the unchanged pass that kills timers/clocks as
    `stable_pairs` = snapshot index pairs where nothing was touched in
    game and the candidate must NOT change).

    expected_deltas[i] is the known in-game change for transition i
    (earn 250 -> +250); None entries accept any change. Matching every
    known delta is near-proof and scores 0.97; changes everywhere also
    looks like that when most of the file flipped (encrypted/compressed
    payload), which caps confidence and says so in the note.
    """
    snaps = [_payload_files(s) for s in snapshots]
    if len(snaps) < 2:
        return []
    deltas = list(expected_deltas or [None] * (len(snaps) - 1))
    while len(deltas) < len(snaps) - 1:
        deltas.append(None)
    out = []
    common = set(snaps[0])
    for s in snaps[1:]:
        common &= set(s)
    for rel in sorted(common):
        per_snap = [s[rel] for s in snaps]
        if len({len(b) for b in per_snap}) != 1:
            continue
        size = len(per_snap[0])
        flip_frac = []
        for a, b in zip(per_snap, per_snap[1:]):
            flip_frac.append(sum(1 for x, y in zip(a, b) if x != y) / max(1, size))
        for typ in types:
            tsize = TYPES[typ][1]
            for endian in ("little", "big") if tsize > 1 else ("little",):
                for off in range(0, size - tsize + 1):
                    vals = [_decode(b, off, typ, endian) for b in per_snap]
                    if any(v is None for v in vals):
                        continue
                    if any(float(v) != float(v) or math.isinf(float(v)) for v in vals):
                        continue
                    ok = True
                    matched = 0
                    known_n = 0
                    seq = []
                    for i, (ov, nv) in enumerate(zip(vals, vals[1:])):
                        if float(ov) == float(nv):
                            ok = False
                            break
                        seq.append(f"{float(ov):g}->{float(nv):g}")
                        exp = deltas[i] if i < len(deltas) else None
                        if exp is not None and not (isinstance(exp, float) and math.isnan(exp)):
                            known_n += 1
                            d = float(nv) - float(ov)
                            tol = 1e-4 if typ.startswith("f") else 0.0
                            if abs(d - float(exp)) > tol * max(1.0, abs(float(exp))):
                                ok = False
                                break
                            matched += 1
                    if not ok:
                        continue
                    for a_i, b_i in stable_pairs:
                        if float(vals[a_i]) != float(vals[b_i]):
                            ok = False
                            break
                    if not ok:
                        continue
                    stat, conf = _guess_stat(typ, float(vals[-1]))
                    conf = max(conf, 0.8 + 0.03 * (len(snaps) - 2))
                    if known_n and matched == known_n:
                        conf = 0.97
                    note = "changed every step: " + ", ".join(seq)
                    if stable_pairs:
                        note += "; stable in untouched pair(s)"
                    if flip_frac and max(flip_frac) > 0.5:
                        conf = min(conf, 0.6)
                        note += "; WARNING most of the file changed (encrypted/compressed?)"
                    out.append({
                        "file": rel, "offset": off, "type": typ, "endian": endian,
                        "value": float(vals[-1]), "previous": float(vals[0]),
                        "stat": stat, "confidence": min(conf, 0.97), "note": note,
                    })
    out.sort(key=lambda c: (-c["confidence"], c["file"], c["offset"]))
    return out


def _crc16_ccitt(data: bytes) -> int:
    crc = 0xFFFF
    for b in data:
        crc ^= b << 8
        for _ in range(8):
            crc = ((crc << 1) ^ 0x1021) & 0xFFFF if crc & 0x8000 else (crc << 1) & 0xFFFF
    return crc


_CHECKSUM_TYPES = (("crc32", 4), ("crc16_ccitt", 2), ("sum32", 4), ("sum16", 2), ("sum8", 1), ("xor8", 1))


def _checksum_of(typ: str, data: bytes, off: int, length: int) -> int:
    covered = data[:off] + data[off + length:]
    if typ == "crc32":
        import zlib
        return zlib.crc32(covered) & 0xFFFFFFFF
    if typ == "crc16_ccitt":
        return _crc16_ccitt(covered)
    if typ == "sum32":
        return sum(covered) & 0xFFFFFFFF
    if typ == "sum16":
        return sum(covered) & 0xFFFF
    if typ == "sum8":
        return sum(covered) & 0xFF
    x = 0
    for b in covered:
        x ^= b
    return x


def discover_checksums(snapshots, max_file_bytes=4 * 1024 * 1024):
    """Find checksum fields the hard way: a stored value that equals a
    named checksum over the rest of the file in EVERY snapshot.

    Cover is `except_self` (the whole file minus the checksum field).
    Candidate offsets: header/trailer regions for CRCs (fast C zlib for
    crc32, capped file size for the bitwise crc16), every offset for the
    sum/xor family ( totals make each test O(1) ). A hit across >=2
    snapshots whose covered bytes actually differ is conclusive for
    practical purposes - that is what makes an auto-recipe trustworthy.
    """
    snaps = [_payload_files(s) for s in snapshots]
    if len(snaps) < 2:
        return []
    out = []
    common = set(snaps[0])
    for s in snaps[1:]:
        common &= set(s)
    for rel in sorted(common):
        per = [s[rel] for s in snaps]
        if any(len(b) > max_file_bytes or len(b) < 8 for b in per):
            continue
        for typ, length in _CHECKSUM_TYPES:
            is_crc = typ.startswith("crc")
            if typ == "crc16_ccitt" and len(per[0]) > 512 * 1024:
                continue
            for endian in ("little", "big") if length > 1 else ("little",):
                if is_crc:
                    n0 = len(per[0])
                    offs = set(range(0, min(n0 - length + 1, 1024), length))
                    offs |= set(range(max(0, n0 - 1024), n0 - length + 1, length))
                    offs.add(0)
                    cand_offs = sorted(o for o in offs if o + length <= n0)
                elif typ in ("sum32", "sum16"):
                    cand_offs = range(0, len(per[0]) - length + 1)     # any offset, sums are O(1) via totals
                else:
                    cand_offs = range(0, len(per[0]) - length + 1)
                fmt = ("<" if endian == "little" else ">") + {1: "B", 2: "H", 4: "I"}[length]
                totals = None
                if not is_crc:
                    totals = []
                    for b in per:
                        if typ.startswith("sum"):
                            totals.append(sum(b))
                        else:
                            x = 0
                            for by in b:
                                x ^= by
                            totals.append(x)
                for off in cand_offs:
                    if any(off + length > len(b) for b in per):
                        continue
                    ok = True
                    differs = False
                    ref = None
                    for idx, b in enumerate(per):
                        covered = b[:off] + b[off + length:]
                        if ref is None:
                            ref = covered
                        elif covered != ref:
                            differs = True
                        if is_crc:
                            want = _checksum_of(typ, b, off, length)
                        elif typ == "xor8":
                            stored_bytes = b[off:off + length]
                            x = totals[idx]
                            for by in stored_bytes:
                                x ^= by
                            want = x
                        else:
                            mask = (1 << (length * 8)) - 1
                            want = (totals[idx] - sum(b[off:off + length])) & mask
                        stored = struct.unpack_from(fmt, b, off)[0]
                        if stored != want:
                            ok = False
                            break
                    if ok and differs:
                        out.append({
                            "file": rel, "type": typ, "offset": off, "length": length,
                            "endian": endian, "cover": "except_self",
                            "confidence": 1.0, "evidence": len(per),
                            "note": f"{typ} over rest of file matches in all {len(per)} snapshots",
                        })
    out.sort(key=lambda c: (c["file"], c["offset"], c["type"]))
    return out


def candidates_to_recipes(candidates, title_id: str, source: str = "valuefinder", checksums=None):
    """Group confirmed candidates by file into schema-1 editor recipes
    (with the `stat` tag the shelf editor form labels fields from)."""
    by_file: dict[str, list] = {}
    seen = set()
    for c in candidates:
        key = (c["file"], c["offset"], c["type"], c["endian"])
        if key in seen:
            continue
        seen.add(key)
        by_file.setdefault(c["file"], []).append(c)
    recipes = []
    for rel, cs in sorted(by_file.items()):
        fields = []
        used_ids = {}
        for c in sorted(cs, key=lambda x: x["offset"]):
            base = (c.get("stat") or "value").replace(" ", "_")
            n = used_ids.get(base, 0)
            used_ids[base] = n + 1
            fid = base if n == 0 else f"{base}_{n + 1}"
            fields.append({
                "id": fid, "label": guess_label(c), "offset": c["offset"],
                "type": c["type"],
                "endian": c["endian"], "stat": c.get("stat", ""),
                "confidence": round(float(c.get("confidence", 0)), 3),
                "help": c.get("note", ""),
            })
        recipe = {
            "schema": 1, "title_id": title_id, "file": rel,
            "source": f"{source}; offsets found automatically - verify in game before trusting",
            "fields": fields,
        }
        cs = (checksums or {}).get(rel)
        if cs:
            recipe["checksum"] = {"type": cs["type"], "offset": cs["offset"], "length": cs["length"],
                                  "endian": cs["endian"], "cover": cs.get("cover", "except_self")}
        recipes.append(recipe)
    return recipes


def pick_top_per_stat(candidates, known_stats=()):
    """One winner per stat (highest confidence), for one-shot auto-recipe."""
    best = {}
    for c in candidates:
        s = c.get("stat") or ""
        if not s:
            continue
        if s not in best or c["confidence"] > best[s]["confidence"]:
            best[s] = c
    wanted = list(known_stats) or sorted(best)
    return [best[s] for s in wanted if s in best]
