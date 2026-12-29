"""PARAM.SFO (PSF) parser/writer.

Layout mirrors RPCS3's Loader/PSF.cpp (verified against upstream):
  header  20 bytes: magic "\\0PSF", version 0x101, key_off, data_off, count (LE u32s)
  index   16 bytes/entry: key_off u16, format u16, len u32, max u32, data_off u32 (LE)
  formats: 0x0004 array, 0x0204 string (NUL-terminated), 0x0404 integer (u32)
  key table is padded to a 4-byte boundary; data entries are packed at
  param_max stride with no per-entry alignment.

Unlike RPCS3's game loader we do NOT enforce a CATEGORY list: savedata
PARAM.SFO files routinely omit it, and the catalog must identify saves,
not boot games.
"""
from __future__ import annotations

import struct
from dataclasses import dataclass, field

MAGIC = b"\x00PSF"
VERSION = 0x101
HEADER = struct.Struct("<4sIIII")          # 20 bytes
INDEX = struct.Struct("<HHIII")            # 16 bytes

FMT_ARRAY = 0x0004
FMT_STRING = 0x0204
FMT_INTEGER = 0x0404


class SfoError(ValueError):
    pass


@dataclass
class Entry:
    fmt: int
    max_size: int                       # param_max as stored
    value: object = ""                  # str for string/array, int for integer

    @property
    def is_string(self) -> bool:
        return self.fmt in (FMT_STRING, FMT_ARRAY)

    def stored_len(self) -> int:
        if self.fmt == FMT_INTEGER:
            return 4
        n = len(self.value.encode("utf-8", "surrogateescape")) if isinstance(self.value, str) else len(self.value)
        return min(self.max_size, n + (1 if self.fmt == FMT_STRING else 0))


@dataclass
class Sfo:
    entries: dict = field(default_factory=dict)   # key -> Entry, insertion order kept on write sort

    def get_string(self, key: str, default: str = "") -> str:
        e = self.entries.get(key)
        if e is None or not e.is_string:
            return default
        return e.value if isinstance(e.value, str) else ""

    def get_int(self, key: str, default: int = 0) -> int:
        e = self.entries.get(key)
        if e is None or e.fmt != FMT_INTEGER:
            return default
        return int(e.value)

    def set_string(self, key: str, value: str, fmt: int = FMT_STRING) -> None:
        e = self.entries.get(key)
        if e is not None and e.is_string:
            need = len(value.encode("utf-8", "surrogateescape")) + (1 if e.fmt == FMT_STRING else 0)
            if need > e.max_size:                      # grow the allocation, never truncate silently
                e.max_size = _align4(need)
            e.value = value
        else:
            need = len(value.encode("utf-8", "surrogateescape")) + (1 if fmt == FMT_STRING else 0)
            self.entries[key] = Entry(fmt, max(_align4(need), 4), value)

    def set_int(self, key: str, value: int) -> None:
        self.entries[key] = Entry(FMT_INTEGER, 4, int(value) & 0xFFFFFFFF)

    # identity helpers for savedata
    @property
    def title_id(self) -> str:
        return self.get_string("TITLE_ID")

    @property
    def savedata_id(self) -> str:
        return self.get_string("SAVEDATA_ID")

    @property
    def title(self) -> str:
        return self.get_string("TITLE") or self.get_string("SAVEDATA_TITLE") or self.title_id


def _align4(n: int) -> int:
    return (n + 3) & ~3


def parse(data: bytes) -> Sfo:
    if len(data) < HEADER.size:
        raise SfoError("truncated: shorter than PSF header")
    magic, version, key_off, data_off, count = HEADER.unpack_from(data, 0)
    if magic != MAGIC:
        raise SfoError("not a PSF file (bad magic)")
    if version != VERSION:
        raise SfoError(f"unsupported PSF version 0x{version:x}")
    if key_off < HEADER.size or key_off > data_off or data_off > len(data):
        raise SfoError("corrupt table offsets")
    if count > 4096:
        raise SfoError("corrupt entry count")
    if HEADER.size + count * INDEX.size > key_off:
        raise SfoError("corrupt index table")
    keys_blob = data[key_off:data_off]
    out = Sfo()
    for i in range(count):
        k_off, fmt, plen, pmax, d_off = INDEX.unpack_from(data, HEADER.size + i * INDEX.size)
        if k_off >= len(keys_blob):
            raise SfoError("key offset out of range")
        end = keys_blob.find(b"\x00", k_off)
        if end < 0:
            raise SfoError("unterminated key")
        key = keys_blob[k_off:end].decode("utf-8", "surrogateescape")
        if key in out.entries:
            raise SfoError(f"duplicate key {key!r}")
        if plen > pmax or d_off + pmax > len(data) - data_off:
            raise SfoError(f"entry {key!r} out of range")
        raw = data[data_off + d_off: data_off + d_off + plen]
        if fmt == FMT_INTEGER:
            if plen != 4 or pmax != 4:
                raise SfoError(f"entry {key!r}: bad integer sizes")
            out.entries[key] = Entry(fmt, pmax, struct.unpack("<I", raw)[0])
        elif fmt in (FMT_STRING, FMT_ARRAY):
            if fmt == FMT_STRING and pmax < 1:
                raise SfoError(f"entry {key!r}: string max_size < 1")
            text = raw.split(b"\x00", 1)[0] if fmt == FMT_STRING else raw
            out.entries[key] = Entry(fmt, pmax, text.decode("utf-8", "surrogateescape"))
        else:
            # Unknown format: keep nothing, but the file is still a PSF.
            # (RPCS3 logs and ignores these too.)
            continue
    return out


def build(sfo: Sfo) -> bytes:
    keys = sorted(sfo.entries)                      # deterministic output
    key_blob = bytearray()
    key_offsets = {}
    for k in keys:
        key_offsets[k] = len(key_blob)
        key_blob += k.encode("utf-8", "surrogateescape") + b"\x00"
    while len(key_blob) % 4:
        key_blob.append(0)
    index_off = HEADER.size
    data_off = index_off + INDEX.size * len(keys) + len(key_blob)
    out = bytearray()
    out += HEADER.pack(MAGIC, VERSION, index_off + INDEX.size * len(keys), data_off, len(keys))
    data = bytearray()
    for k in keys:
        e = sfo.entries[k]
        raw = struct.pack("<I", int(e.value) & 0xFFFFFFFF) if e.fmt == FMT_INTEGER else \
            (e.value.encode("utf-8", "surrogateescape") if isinstance(e.value, str) else bytes(e.value))
        if e.fmt == FMT_STRING:
            raw += b"\x00"
        raw = raw[: e.max_size].ljust(e.max_size, b"\x00")
        out += INDEX.pack(key_offsets[k], e.fmt, e.stored_len(), e.max_size, len(data))
        data += raw
    out += key_blob
    out += data
    return bytes(out)
