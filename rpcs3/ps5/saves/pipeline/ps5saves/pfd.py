"""PS3 PARAM.PFD handling (Apollo/pfdtool format, python port).

Format and algorithms mirror bucanero/apollo-patcher
`core/ps3/pfd_savedata.c` (itself derived from flatz's pfdtool via
apollo-ps3), verified against that source 2026-12-28:

  * Header: BE u64 magic "PFDB", version (3 or 4); 16-byte header key
    (signature IV); 64-byte encrypted signature block (AES-CBC,
    syscon-manager key): bottom_hash || top_hash || hash_key || pad.
  * Hash table @96: BE capacity/reserved/used, then capacity u64
    bucket heads. Entry table follows; 272-byte packed entries:
    additional_index u64, name[65]+pad7, key[64] (encrypted),
    file_hashes[4][20], pad40, file_size u64 (BE).
  * real_hash_key: V3 = stored hash_key; V4 = HMAC-SHA1(keygen, it).
  * Entry file hash[0] = HMAC-SHA1(entry_hash_key, on-disk bytes).
    entry_hash_key splices 4 constants into the 16-byte secure file
    ID (positions 1,2,5,8 = 11,15,14,10); PARAM.SFO uses the
    savegame_param_sfo key instead.
  * Entry AES key: CBC-decrypt(syscon, IV=hash_key[:16], key[64]);
    first 16 bytes key the file cipher.
  * File cipher per 16-byte block i (BE counter):
    dec: p = AES-DEC(k,c) XOR AES-ENC(k, BE64(i)||0); exact inverse enc.
  * Resign: entry signature table = HMAC(real_hash_key, bucket chain
    name[65]+entry[80..272] updates); empty buckets get HMAC of "".
    bottom = HMAC(real, signature table), top = HMAC(real, hash
    table bytes); signature block re-encrypted.

The PFD entry table is authoritative for what is encrypted: a game
that encrypts nothing has only a PARAM.SFO entry and its payloads are
already plaintext (verified on apollo-saves BCES00006).

decrypt_save_files() refuses to hand back garbage: a protected file
is only accepted when its hash[0] matches AND decrypt->re-encrypt
round-trips byte-identical to the on-disk ciphertext.
"""
from __future__ import annotations

import fnmatch
import hashlib
import hmac as hmac_mod
import re
import struct

MAGIC = 0x50464442
VERSIONS = (3, 4)
ENTRY_SIZE = 272
E_NAME, E_KEY, E_HASHES, E_SIZE = 8, 80, 144, 264
HASH_TABLE_OFF = 96
ENTRY_NAME_SIZE = 65
MAX_CAPACITY = 4096
MAX_RESERVED = 8192

_XOR = bytes([0xD4, 0xD1, 0x6B, 0x0C, 0x5D, 0xB0, 0x87, 0x91])


def _unscramble(data: bytes) -> bytes:
    return bytes(b ^ _XOR[i % 8] for i, b in enumerate(data))


SYSCON_MANAGER_KEY = _unscramble(bytes.fromhex("00C2D39A3E51790EA1C55637E9E6D5E5"))
KEYGEN_KEY = _unscramble(bytes.fromhex("BFCBA5AE1B07C26C5B421D375B5C135C8799508E"))
FALLBACK_DISC_HASH_KEY = _unscramble(bytes.fromhex("05108A07C1E4F9F94F5136C1CAA0491C"))
AUTHENTICATION_ID = _unscramble(bytes.fromhex("C4C16B0C5CB08792"))
SAVEGAME_PARAM_SFO_KEY = _unscramble(bytes.fromhex("D8D96B0254B58395D9D0640C59B68593DDD7660F"))
TROPHY_PARAM_SFO_KEY = _unscramble(bytes.fromhex("898A0F754AB2C90A6C025B443629E9E889AE289E"))
# Scrambled constants extracted verbatim from apollo-patcher pfd_savedata.c.
TROPHY_KEYS = {
    "TROPSYS.DAT": _unscramble(bytes.fromhex("6451AF03AEE8E3A75DF97C3AFB0F9218F82FCF3A")),
    "TROPUSR.DAT": _unscramble(bytes.fromhex("53C084F85B21B898E3207EF6EF8D66385DAB1396")),
    "TROPTRNS.DAT": _unscramble(bytes.fromhex("453FEA59077C9BDE617B8E4A714E9BF3707E5DA9")),
    "TROPCONF.SFM": _unscramble(bytes.fromhex("363C58CB41F4C97A1533566F07686FBE9A1B2598")),
}


class PfdError(ValueError):
    pass


def _u64(b: bytes, o: int) -> int:
    return struct.unpack_from(">Q", b, o)[0]


def _hmac_sha1(key: bytes, data: bytes) -> bytes:
    return hmac_mod.new(key, data, hashlib.sha1).digest()


def _aes_ecb(key: bytes, data: bytes, encrypt: bool) -> bytes:
    from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
    ctx = Cipher(algorithms.AES(key), modes.ECB()).encryptor() if encrypt \
        else Cipher(algorithms.AES(key), modes.ECB()).decryptor()
    return ctx.update(data) + ctx.finalize()


def _aes_cbc(key: bytes, iv: bytes, data: bytes, encrypt: bool) -> bytes:
    from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
    ctx = Cipher(algorithms.AES(key), modes.CBC(iv)).encryptor() if encrypt \
        else Cipher(algorithms.AES(key), modes.CBC(iv)).decryptor()
    return ctx.update(data) + ctx.finalize()


class PfdEntry:
    __slots__ = ("index", "name", "key_enc", "hashes", "file_size", "additional", "offset")

    def __init__(self, index, offset, raw: bytes):
        self.index = index
        self.offset = offset
        self.additional = _u64(raw, offset)
        self.name = raw[offset + E_NAME:offset + E_NAME + ENTRY_NAME_SIZE].split(b"\x00")[0].decode("utf-8", "replace")
        self.key_enc = raw[offset + E_KEY:offset + E_KEY + 64]
        self.hashes = [raw[offset + E_HASHES + i * 20:offset + E_HASHES + (i + 1) * 20] for i in range(4)]
        self.file_size = _u64(raw, offset + E_SIZE)


class PfdFile:
    def __init__(self, data: bytes):
        self.raw = bytearray(data)
        if len(data) < HASH_TABLE_OFF + 24:
            raise PfdError("PFD too small")
        if _u64(data, 0) != MAGIC:
            raise PfdError("bad PFD magic")
        self.version = _u64(data, 8)
        if self.version not in VERSIONS:
            raise PfdError(f"unsupported PFD version {self.version}")
        self.capacity = _u64(data, HASH_TABLE_OFF)
        self.reserved = _u64(data, HASH_TABLE_OFF + 8)
        self.used = _u64(data, HASH_TABLE_OFF + 16)
        if not (0 < self.capacity <= MAX_CAPACITY) or self.reserved > MAX_RESERVED or self.used > self.reserved:
            raise PfdError("implausible PFD table sizes")
        self.ht_size = 24 + self.capacity * 8
        self.et_off = HASH_TABLE_OFF + self.ht_size
        self.est_off = self.et_off + self.reserved * ENTRY_SIZE
        self.est_size = self.capacity * 20
        if self.est_off + self.est_size > len(data):
            raise PfdError("PFD truncated for its table sizes")
        self.header_key = bytes(data[16:32])
        sig = _aes_cbc(SYSCON_MANAGER_KEY, self.header_key, bytes(data[32:96]), False)
        self.signature_plain = sig
        stored_key = sig[40:60]
        self.real_hash_key = _hmac_sha1(KEYGEN_KEY, stored_key) if self.version == 4 else stored_key
        self.entries = []
        for i in range(self.used):
            off = self.et_off + i * ENTRY_SIZE
            self.entries.append(PfdEntry(i, off, bytes(self.raw)))

    def entry(self, name: str):
        for e in self.entries:
            if e.name.upper() == name.upper():
                return e
        return None

    def protected_names(self):
        return [e.name for e in self.entries if e.name.upper() != "PARAM.SFO"]

    # -- keys ---------------------------------------------------------------
    def entry_hash_key(self, name: str, sfid: bytes | None) -> bytes:
        uname = name.upper()
        if uname == "PARAM.SFO":
            return SAVEGAME_PARAM_SFO_KEY
        if uname in TROPHY_KEYS:
            return TROPHY_KEYS[uname]
        if sfid is None:
            raise PfdError(f"no secure file ID for {name}")
        out = bytearray(20)
        j = 0
        consts = {1: 11, 2: 15, 5: 14, 8: 10}
        for i in range(20):
            if i in consts:
                out[i] = consts[i]
            else:
                out[i] = sfid[j]
                j += 1
        return bytes(out)

    def unwrap_entry_key(self, entry: PfdEntry, sfid: bytes | None) -> bytes:
        hk = self.entry_hash_key(entry.name, sfid)
        return _aes_cbc(SYSCON_MANAGER_KEY, hk[:16], entry.key_enc, False)[:16]

    # -- cipher ---------------------------------------------------------------
    @staticmethod
    def _crypt(data: bytes, key: bytes, encrypting: bool) -> bytes:
        # Block i uses counter BE64(i)||0 (big-endian 64-bit block index in
        # the top half). OpenSSL's CTR puts the counter in the low half, so
        # build the counter blocks and run one ECB pass for the keystream.
        # numpy makes the XOR O(n) in C; a block loop in Python took minutes
        # on large saves.
        n = len(data) // 16
        if n == 0:
            return data
        import numpy as np
        from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
        ctr = np.empty((n, 2), dtype=">u8")
        ctr[:, 0] = np.arange(n, dtype=">u8")
        ctr[:, 1] = 0
        enc = Cipher(algorithms.AES(key), modes.ECB()).encryptor()
        ks = np.frombuffer(enc.update(ctr.tobytes()) + enc.finalize(), dtype=np.uint8)
        body = np.frombuffer(data[:n * 16], dtype=np.uint8).copy()
        if encrypting:
            xor = body ^ ks
            e2 = Cipher(algorithms.AES(key), modes.ECB()).encryptor()
            out = np.frombuffer(e2.update(xor.tobytes()) + e2.finalize(), dtype=np.uint8).copy()
        else:
            d = Cipher(algorithms.AES(key), modes.ECB()).decryptor()
            blocks = np.frombuffer(d.update(data[:n * 16]) + d.finalize(), dtype=np.uint8).copy()
            out = blocks ^ ks
        return out.tobytes() + data[n * 16:]

    def decrypt_aligned(self, entry: PfdEntry, disk: bytes, sfid: bytes | None) -> bytes:
        """Full aligned plaintext (padding bytes past file_size kept —
        the console does not zero them, so roundtrips must too)."""
        aligned = (entry.file_size + 15) & ~15
        if len(disk) < aligned:
            raise PfdError(f"{entry.name}: disk file shorter than PFD entry ({len(disk)} < {aligned})")
        key = self.unwrap_entry_key(entry, sfid)
        return self._crypt(disk[:aligned], key, False)

    def decrypt_entry(self, entry: PfdEntry, disk: bytes, sfid: bytes | None) -> bytes:
        return self.decrypt_aligned(entry, disk, sfid)[:entry.file_size]

    def encrypt_entry(self, entry: PfdEntry, plain: bytes, sfid: bytes | None) -> bytes:
        aligned = (len(plain) + 15) & ~15
        buf = plain + b"\x00" * (aligned - len(plain))
        key = self.unwrap_entry_key(entry, sfid)
        return self._crypt(buf, key, True)

    def verify_file_hash(self, entry: PfdEntry, disk: bytes, sfid: bytes | None) -> bool:
        hk = self.entry_hash_key(entry.name, sfid)
        return _hmac_sha1(hk, disk) == entry.hashes[0]

    # -- signature table / resign ---------------------------------------------
    def _bucket_index(self, name: str) -> int:
        h = 0
        for ch in name.encode():
            h = (h * 31 + ch) & 0xFFFFFFFFFFFFFFFF
        return h % self.capacity

    def _entry_signature(self, name: str) -> bytes:
        # Walk the bucket chain from the hash-table head.
        heads_off = HASH_TABLE_OFF + 24
        cur = _u64(self.raw, heads_off + self._bucket_index(name) * 8)
        mac = hmac_mod.new(self.real_hash_key, digestmod=hashlib.sha1)
        steps = 0
        found = False
        while cur < self.reserved and steps <= self.reserved:
            off = self.et_off + cur * ENTRY_SIZE
            mac.update(bytes(self.raw[off + E_NAME:off + E_NAME + 65]))
            mac.update(bytes(self.raw[off + E_KEY:off + E_KEY + 192]))
            cur = _u64(self.raw, off)
            steps += 1
            found = True
        if not found:
            raise PfdError(f"bucket chain for {name} is empty/broken")
        return mac.digest()

    def resign(self) -> bytes:
        raw = bytearray(self.raw)
        empty_hash = _hmac_sha1(self.real_hash_key, b"")
        for i in range(self.capacity):
            raw[self.est_off + i * 20:self.est_off + (i + 1) * 20] = empty_hash
        for e in self.entries:
            raw[self.est_off + self._bucket_index(e.name) * 20:
                self.est_off + (self._bucket_index(e.name) + 1) * 20] = self._entry_signature(e.name)
        sig = bytearray(self.signature_plain)
        sig[0:20] = _hmac_sha1(self.real_hash_key, bytes(raw[self.est_off:self.est_off + self.est_size]))
        sig[20:40] = _hmac_sha1(self.real_hash_key, bytes(raw[HASH_TABLE_OFF:HASH_TABLE_OFF + self.ht_size]))
        raw[32:96] = _aes_cbc(SYSCON_MANAGER_KEY, self.header_key, bytes(sig), True)
        return bytes(raw)

    def verify_signatures(self) -> bool:
        """Entry signature table + top/bottom hashes still match."""
        try:
            rebuilt = PfdFile(self.resign())
        except PfdError:
            return False
        return bytes(self.raw) == rebuilt.raw


def parse_entry_names(pfd: bytes):
    """(protected_payload_names, ok) — name listing only, no crypto.
    Used by ingest/verify classification: the entry table is the
    authoritative answer to what is encrypted."""
    try:
        pf = PfdFile(pfd)
        return pf.protected_names(), True
    except PfdError:
        return [], False


def update_entry_hash0(pfd: bytes, name: str, disk_plain_or_cipher: bytes, sfid: bytes | None) -> bytes:
    """apfd_update_file semantics: record size + hash[0] for a file whose
    on-disk form is `disk_plain_or_cipher`, then resign."""
    pf = PfdFile(pfd)
    entry = pf.entry(name)
    if entry is None:
        raise PfdError(f"no PFD entry for {name}")
    hk = pf.entry_hash_key(name, sfid)
    raw = bytearray(pf.raw)
    struct.pack_into(">Q", raw, entry.offset + E_SIZE, len(disk_plain_or_cipher))
    raw[entry.offset + E_HASHES:entry.offset + E_HASHES + 20] = _hmac_sha1(hk, disk_plain_or_cipher)
    return PfdFile(bytes(raw)).resign()


def decrypt_save_files(files: dict, sfid_for) -> tuple[dict, dict]:
    """Decrypt every PFD-protected payload in a save folder (files:
    relpath -> bytes, flat names). Returns (new_files, report).
    Raises PfdError if any protected file fails hash or roundtrip —
    never hand back unverified plaintext."""
    pfd_bytes = None
    for rel, data in files.items():
        if rel.upper() == "PARAM.PFD":
            pfd_bytes = data
            break
    if pfd_bytes is None:
        return dict(files), {"protected": [], "decrypted": []}
    pf = PfdFile(pfd_bytes)
    out = dict(files)
    report = {"protected": [], "decrypted": [], "version": pf.version}
    by_upper = {r.upper(): r for r in files}
    for entry in pf.entries:
        if entry.name.upper() == "PARAM.SFO":
            continue
        report["protected"].append(entry.name)
        rel = by_upper.get(entry.name.upper())
        if rel is None:
            raise PfdError(f"PFD entry {entry.name} has no file in the save")
        disk = files[rel]
        resolved = sfid_for(entry.name)
        candidates = resolved if isinstance(resolved, (list, tuple)) else [resolved]
        plain = None
        for sfid in candidates:
            if sfid is None:
                continue
            if not pf.verify_file_hash(entry, disk, sfid):
                continue
            plain_aligned = pf.decrypt_aligned(entry, disk, sfid)
            if pf.encrypt_entry(entry, plain_aligned, sfid) == disk[:(entry.file_size + 15) & ~15]:
                plain = plain_aligned[:entry.file_size]
                break
        if plain is None:
            raise PfdError(f"{entry.name}: hash[0]/roundtrip failed for every candidate key — damaged save or missing key DB entry")
        out[rel] = plain
        report["decrypted"].append(entry.name)
    return out, report


def unsigned_account(sfo_bytes: bytes) -> bytes:
    """Zero the account binding (ACCOUNT_ID field + PARAMS copy at
    +0x30) — the shared/unsigned form Apollo writes (research:
    apfd_sfo_set_account_id writes both copies; zeroed = no account)."""
    from . import sfo as sfo_mod
    parsed = sfo_mod.parse(sfo_bytes)
    # Entry offsets: recompute absolute data offsets like the parser does.
    magic, version, key_off, data_off, count = sfo_mod.HEADER.unpack_from(sfo_bytes, 0)
    buf = bytearray(sfo_bytes)
    for i in range(count):
        k_off, fmt, plen, pmax, d_off = sfo_mod.INDEX.unpack_from(sfo_bytes, sfo_mod.HEADER.size + i * sfo_mod.INDEX.size)
        key = sfo_bytes[key_off + k_off:sfo_bytes.find(b"\x00", key_off + k_off)].decode()
        start = data_off + d_off
        if key == "ACCOUNT_ID" and plen >= 16:
            buf[start:start + 16] = b"0" * 16
        if key == "PARAMS" and plen >= 0x30 + 16:
            buf[start + 0x30:start + 0x30 + 16] = b"0" * 16
    _ = parsed
    return bytes(buf)


# -- games.conf (apollo-patches PS3 key database) ------------------------------

class _Section:
    __slots__ = ("ids", "disc_hash_key", "sfids")

    def __init__(self, ids):
        self.ids = ids
        self.disc_hash_key = None
        self.sfids = []          # [(pattern, bytes)] in file order


def parse_games_conf(text):
    if isinstance(text, (bytes, bytearray)):
        text = bytes(text).decode("latin-1")   # the file carries legacy 8-bit title bytes
    sections = []
    cur = None
    for raw in text.splitlines():
        line = raw.strip()
        if not line or line.startswith(";"):
            continue
        if line.startswith("[") and line.endswith("]"):
            ids = [x.strip() for x in line[1:-1].split("/") if x.strip()]
            cur = _Section(ids)
            sections.append(cur)
            continue
        if cur is None:
            continue
        if line.startswith("disc_hash_key="):
            v = line[len("disc_hash_key="):].strip()
            if re.fullmatch(r"[0-9a-fA-F]{32}", v):
                cur.disc_hash_key = bytes.fromhex(v)
        elif line.startswith("secure_file_id:"):
            rest = line[len("secure_file_id:"):]
            pat, eq, val = rest.partition("=")
            val = val.strip()
            if eq and re.fullmatch(r"[0-9a-fA-F]{32}", val):
                cur.sfids.append((pat.strip(), bytes.fromhex(val)))
    return sections


def _section_score(ids, directory: str) -> int:
    best = 0
    d = directory.upper()
    for ident in ids:
        if ident and d.startswith(ident.upper()) and len(ident) > best:
            best = len(ident)
    return best


def sfid_for_file(sections, directory: str, file_name: str):
    """apollo-patcher lookup rules: longest section-id prefix of the
    save directory wins; first matching pattern in file order wins.
    `UNPROTECTED` is the match-all key of unprotected games."""
    best, best_score = None, 0
    for s in sections:
        sc = _section_score(s.ids, directory)
        if sc > best_score:
            best, best_score = s, sc
    if best is None:
        return None
    for pattern, sfid in best.sfids:
        if pattern.upper() == "UNPROTECTED":
            return sfid
        if fnmatch.fnmatchcase(file_name.upper(), pattern.upper()):
            return sfid
    return None


def sfid_candidates(sections, directory: str, file_name: str):
    """Distinct candidate SFIDs ordered by section score (longest
    directory prefix first), then file order. Real saves mix keys
    per file (DiRT 3's SECUINFO.BIN answers to the title section
    while its .DAT files answer to the PROFILE section), so callers
    try candidates until hash[0] + roundtrip verify."""
    scored = []
    for idx, s in enumerate(sections):
        sc = _section_score(s.ids, directory)
        if sc:
            scored.append((-sc, idx, s))
    scored.sort()
    out, seen = [], set()
    for _neg, _idx, s in scored:
        for pattern, sfid in s.sfids:
            if pattern.upper() == "UNPROTECTED" or fnmatch.fnmatchcase(file_name.upper(), pattern.upper()):
                if sfid not in seen:
                    seen.add(sfid)
                    out.append(sfid)
                break          # first matching pattern per section only
    return out


def disc_hash_key_for(sections, directory: str):
    best, best_score = None, 0
    for s in sections:
        sc = _section_score(s.ids, directory)
        if sc > best_score:
            best, best_score = s, sc
    return best.disc_hash_key if best else None
