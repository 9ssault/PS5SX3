"""Pipeline self-tests: SFO, sandbox ingest, dedupe, catalog + signing.

Run: python3 -m unittest discover -s tests   (from pipeline/)
"""
import hashlib
import io
import json
import struct
import tempfile
import unittest
import zipfile
from pathlib import Path

import sys
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from ps5saves import sfo as sfo_mod
from ps5saves.adapters import GameFaQSSaveAdapter
from ps5saves.catalog import build_catalog
from ps5saves.cli import Layout, make_demo_save
from ps5saves.ingest import IngestError, ingest_bytes, ingest_path


def make_zip(entries):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        for name, data in entries.items():
            zf.writestr(name, data)
    return buf.getvalue()


def demo_sfo_bytes(title_id="TEST00001", savedata_id="TEST00001-DEMO01"):
    s = sfo_mod.Sfo()
    s.set_string("TITLE_ID", title_id)
    s.set_string("SAVEDATA_ID", savedata_id)
    s.set_string("TITLE", "Demo")
    s.set_string("CATEGORY", "SD")
    s.set_string("SAVEDATA_DIRECTORY", savedata_id)
    s.set_int("ATTRIBUTE", 7)
    return sfo_mod.build(s)


class SfoTest(unittest.TestCase):
    def test_roundtrip(self):
        b = demo_sfo_bytes()
        s = sfo_mod.parse(b)
        self.assertEqual(s.title_id, "TEST00001")
        self.assertEqual(s.savedata_id, "TEST00001-DEMO01")
        self.assertEqual(s.get_int("ATTRIBUTE"), 7)
        self.assertEqual(sfo_mod.build(s), b)  # deterministic

    def test_bad_magic(self):
        with self.assertRaises(sfo_mod.SfoError):
            sfo_mod.parse(b"NOPE" + b"\x00" * 40)


class IngestTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.lay = Layout(Path(self.tmp.name) / "work")

    def test_ingest_zip_ready(self):
        data = make_zip({
            "TEST00001-DEMO01/PARAM.SFO": demo_sfo_bytes(),
            "TEST00001-DEMO01/SAVE.DAT": b"x" * 32,
            "TEST00001-DEMO01/ICON0.PNG": b"\x89PNG",
        })
        m = ingest_bytes(data, "save.zip", {"author": "t"}, self.lay.db, self.lay.cold, self.lay.blobs, self.lay.publish)
        self.assertEqual(m["decrypt"]["state"], "ready")
        self.assertEqual(m["title_id"], "TEST00001")
        self.assertTrue((self.lay.blobs / m["blob_sha256"][:2] / m["blob_sha256"]).exists())

    def test_zip_slip_rejected(self):
        data = make_zip({"../evil.txt": b"x", "TEST00001-DEMO01/PARAM.SFO": demo_sfo_bytes()})
        with self.assertRaises(IngestError):
            ingest_bytes(data, "evil.zip", {}, self.lay.db, self.lay.cold, self.lay.blobs, self.lay.publish)

    def test_executable_rejected(self):
        data = make_zip({"TEST00001-DEMO01/PARAM.SFO": demo_sfo_bytes(), "TEST00001-DEMO01/run.exe": b"MZ"})
        with self.assertRaises(IngestError):
            ingest_bytes(data, "evil.zip", {}, self.lay.db, self.lay.cold, self.lay.blobs, self.lay.publish)

    def test_psu_is_needs_decrypt_not_ready(self):
        m = ingest_bytes(b"PSU\x00" + b"\x00" * 100, "x.psu", {"title_id": "TEST00001"},
                         self.lay.db, self.lay.cold, self.lay.blobs, self.lay.publish)
        self.assertEqual(m["decrypt"]["state"], "needs_decrypt")

    def test_dedupe_same_save_twice(self):
        entries = {"TEST00001-DEMO01/PARAM.SFO": demo_sfo_bytes(), "TEST00001-DEMO01/SAVE.DAT": b"y" * 16}
        d1 = make_zip(entries)
        d2 = make_zip(entries)
        m1 = ingest_bytes(d1, "a.zip", {}, self.lay.db, self.lay.cold, self.lay.blobs, self.lay.publish)
        m2 = ingest_bytes(d2, "b.zip", {}, self.lay.db, self.lay.cold, self.lay.blobs, self.lay.publish)
        self.assertEqual(m1["normalized_sha256"], m2["normalized_sha256"])
        self.assertEqual(len(self.lay.db.all_manifests()), 1)

    def test_folder_ingest(self):
        folder = Path(self.tmp.name) / "BLUS30001-DEMO01"
        make_demo_save(folder, "BLUS30001", "BLUS30001-DEMO01", "Catalog Example", 5, 1)
        m = ingest_path(folder, {"author": "t"}, self.lay.db, self.lay.cold, self.lay.blobs, self.lay.publish)
        self.assertEqual(m["title_id"], "BLUS30001")


class CatalogTest(unittest.TestCase):
    def test_build_and_shelf_index(self):
        tmp = tempfile.TemporaryDirectory()
        root = Path(tmp.name)
        lay = Layout(root / "work")
        for tid, sid, title in [("TEST00001", "TEST00001-DEMO01", "A"), ("TEST00002", "TEST00002-DEMO01", "B")]:
            folder = root / f"{tid}-DEMO01"
            make_demo_save(folder, tid, sid, title, 10, 2)
            ingest_path(folder, {"author": "seed"}, lay.db, lay.cold, lay.blobs, lay.publish)
        out = root / "catalog"
        idx = build_catalog(lay.publish, lay.blobs, out, titles=["TEST00001", "TEST00002", "TEST00003"])
        self.assertEqual(idx["save_count"], 2)
        self.assertEqual(idx["installable"], 2)
        lines = (out / "index.txt").read_text().splitlines()
        self.assertEqual(lines[0], "PS5SX3-SAVES-INDEX-1")
        self.assertEqual(len(lines), 3)
        for line in lines[1:]:
            self.assertEqual(len(line.split("\t")), 17)
        cov = json.loads((out / "coverage.json").read_text())
        self.assertEqual(cov["titles_total"], 3)
        self.assertEqual(cov["titles_with_saves"], 2)
        # blob hashes verify
        for line in lines[1:]:
            cols = line.split("\t")
            blob = out / cols[7]
            self.assertEqual(hashlib.sha256(blob.read_bytes()).hexdigest(), cols[6])

    def test_blocklist_filters(self):
        tmp = tempfile.TemporaryDirectory()
        root = Path(tmp.name)
        lay = Layout(root / "work")
        folder = root / "TEST00001-DEMO01"
        make_demo_save(folder, "TEST00001", "TEST00001-DEMO01", "A", 1, 1)
        m = ingest_path(folder, {}, lay.db, lay.cold, lay.blobs, lay.publish)
        out = root / "catalog"
        idx = build_catalog(lay.publish, lay.blobs, out, blocklist={m["blob_sha256"]})
        self.assertEqual(idx["save_count"], 0)


class SignTest(unittest.TestCase):
    def test_ed25519_roundtrip(self):
        from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey, Ed25519PublicKey
        from cryptography.hazmat.primitives import serialization
        tmp = tempfile.TemporaryDirectory()
        root = Path(tmp.name)
        key = Ed25519PrivateKey.generate()
        pem = root / "k.pem"
        pem.write_bytes(key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()))
        lay = Layout(root / "work")
        folder = root / "s"
        make_demo_save(folder, "TEST00001", "TEST00001-DEMO01", "A", 1, 1)
        ingest_path(folder, {}, lay.db, lay.cold, lay.blobs, lay.publish)
        out = root / "cat"
        build_catalog(lay.publish, lay.blobs, out, signing_key=pem)
        pub = Ed25519PublicKey.from_public_bytes(key.public_key().public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw))
        pub.verify((out / "index.json.sig").read_bytes(), (out / "index.json").read_bytes())  # raises if bad


class AdapterParseTest(unittest.TestCase):
    def test_gamefaqs_page_parse(self):
        html = '<a href="/ps3/12345/save/999/x.zip">My save</a> <a href="/news">n</a>'
        recs = GameFaQSSaveAdapter.parse_page(html, "https://gamefaqs.gamespot.com/ps3/12345/saves")
        self.assertEqual(len(recs), 1)
        self.assertTrue(recs[0]["file_url"].endswith("x.zip"))


class ValueFindTest(unittest.TestCase):
    def _planted(self):
        from ps5saves import valuefind as vf
        data = bytearray((i * 37 + 11) % 256 for i in range(8192))
        struct.pack_into("<I", data, 1000, 5000)      # cash u32le
        struct.pack_into("<f", data, 2000, 73.0)      # health f32le
        struct.pack_into("<f", data, 2004, 100.0)     # max health right after
        struct.pack_into("<H", data, 3000, 12)        # level u16le
        struct.pack_into(">I", data, 4000, 5000)      # cash copy, big-endian
        return {"SAVE.DAT": bytes(data)}

    def test_exact_finds_both_endians(self):
        from ps5saves.valuefind import scan_exact
        rows = scan_exact(self._planted(), 5000, known_stat="cash")
        hits = {(r["offset"], r["type"], r["endian"]) for r in rows}
        self.assertIn((1000, "u32", "little"), hits)
        self.assertIn((4000, "u32", "big"), hits)
        self.assertTrue(all(r["stat"] == "cash" for r in rows[:2]))

    def test_known_stat_jumps_queue(self):
        from ps5saves.valuefind import scan_stats
        rows = scan_stats(self._planted(), {"cash": 5000})
        top = [r for r in rows if r["stat"] == "cash"]
        self.assertTrue(top and top[0]["offset"] in (1000, 4000))
        self.assertGreaterEqual(top[0]["confidence"], 0.98)

    def test_health_pair_detected(self):
        from ps5saves.valuefind import scan_stats
        rows = scan_stats(self._planted())
        health = [r for r in rows if r["stat"] == "health" and r["offset"] == 2000]
        self.assertTrue(health, rows[:5])
        self.assertGreaterEqual(health[0]["confidence"], 0.8)
        maxh = [r for r in rows if r["stat"] == "max_health"]
        self.assertTrue(any(r["offset"] == 2004 for r in maxh))

    def test_diff_finds_changed_cash(self):
        from ps5saves.valuefind import scan_diff
        old = self._planted()
        new_data = bytearray(old["SAVE.DAT"])
        struct.pack_into("<I", new_data, 1000, 7500)
        struct.pack_into("<f", new_data, 2000, 41.0)
        rows = scan_diff(old, {"SAVE.DAT": bytes(new_data)})
        cash = [r for r in rows if r["offset"] == 1000 and r["type"] == "u32" and r["endian"] == "little"]
        self.assertTrue(cash, rows[:5])
        self.assertEqual(cash[0]["previous"], 5000)
        self.assertEqual(cash[0]["value"], 7500)

    def test_apply_and_auto_recipe(self):
        from ps5saves.valuefind import (apply_value, candidates_to_recipes,
                                        pick_top_per_stat, scan_diff)
        files = self._planted()
        new_data = bytearray(files["SAVE.DAT"]); struct.pack_into("<I", new_data, 1000, 7500)
        picked = pick_top_per_stat(scan_diff(files, {"SAVE.DAT": bytes(new_data)}))
        recipes = candidates_to_recipes(picked, "TEST00001")
        self.assertTrue(recipes)
        fields = [f for r in recipes for f in r["fields"]]
        self.assertTrue(any(f["stat"] == "cash" and f["offset"] == 1000 for f in fields), fields)
        edited = apply_value(files["SAVE.DAT"], {"offset": 1000, "type": "u32", "endian": "little"}, 99999)
        self.assertEqual(struct.unpack_from("<I", edited, 1000)[0], 99999)

    def test_capture_excludes_metadata(self):
        from ps5saves.valuefind import capture_files
        with tempfile.TemporaryDirectory() as td:
            folder = Path(td) / "save"; make_demo_save(folder, "TEST00001", "TEST00001-DEMO01", "A", 1, 1)
            files = capture_files(folder=folder)
            self.assertIn("SAVE.DAT", files)
            self.assertNotIn("PARAM.SFO", files)


class AccuracyTest(unittest.TestCase):
    def _snap(self, cash, timer):
        data = bytearray((i * 37 + 11) % 256 for i in range(2048))
        struct.pack_into("<I", data, 100, cash)
        struct.pack_into("<I", data, 200, timer)
        struct.pack_into("<f", data, 500, 86.7)
        return {"SAVE.DAT": bytes(data)}

    def test_multi_delta_triangulation(self):
        from ps5saves.valuefind import scan_diff_multi
        snaps = [self._snap(5000, 60), self._snap(5250, 120), self._snap(5000, 180)]
        rows = scan_diff_multi(snaps, expected_deltas=[250, -250])
        hits = {(r["offset"], r["type"]) for r in rows}
        self.assertIn((100, "u32"), hits)
        self.assertNotIn((200, "u32"), hits)          # timer changes too, but not by the known delta
        cash = [r for r in rows if r["offset"] == 100 and r["type"] == "u32"][0]
        self.assertGreaterEqual(cash["confidence"], 0.97)

    def test_multi_stable_pair_kills_noise(self):
        from ps5saves.valuefind import scan_diff_multi
        a = self._snap(5000, 60)
        b_data = bytearray(a["SAVE.DAT"]); struct.pack_into("<I", b_data, 200, 999)
        b = {"SAVE.DAT": bytes(b_data)}
        rows = scan_diff_multi([a, b], stable_pairs=[(0, 1)])
        self.assertFalse(any(r["offset"] == 200 for r in rows))

    def test_between_finds_rounded_float(self):
        from ps5saves.valuefind import scan_between
        rows = scan_between(self._snap(1, 1), 86.5, 87.5)
        self.assertTrue(any(r["offset"] == 500 and r["type"] == "f32" for r in rows))

    def test_checksum_discovery(self):
        import zlib
        from ps5saves.valuefind import discover_checksums
        snaps = []
        for cash in (5000, 7500, 100):
            data = bytearray((i * 13 + 7) % 256 for i in range(512))
            struct.pack_into("<I", data, 100, cash)
            struct.pack_into("<I", data, 0, zlib.crc32(bytes(data[4:])) & 0xFFFFFFFF)
            snaps.append({"SAVE.DAT": bytes(data)})
        found = discover_checksums(snaps)
        hits = [(c["offset"], c["type"], c["endian"]) for c in found]
        self.assertIn((0, "crc32", "little"), hits)

    def test_pfd_means_needs_decrypt_and_folder_name(self):
        with tempfile.TemporaryDirectory() as td:
            lay = Layout(Path(td) / "work")
            s = sfo_mod.Sfo()
            s.set_string("TITLE_ID", "BLUS30001")
            s.set_string("SAVEDATA_DIRECTORY", "BLUS30001_savedata_01")
            s.set_string("TITLE", "X")
            s.set_int("*SAVE.DAT", 1)
            data = make_zip({
                "whatever/PARAM.SFO": sfo_mod.build(s),
                "whatever/PARAM.PFD": b"\x00" * 64,
                "whatever/SAVE.DAT": b"z" * 32,
            })
            m = ingest_bytes(data, "s.zip", {}, lay.db, lay.cold, lay.blobs, lay.publish)
            self.assertEqual(m["decrypt"]["state"], "needs_decrypt")
            self.assertEqual(m["folder_name"], "BLUS30001_savedata_01")
            self.assertEqual(m["region"], "US")
            self.assertEqual(m["protected_files_marked"], ["SAVE.DAT"])

    def test_quality_tiers(self):
        from ps5saves.ingest import quality_of
        self.assertEqual(quality_of([{"build": "x", "method": "rpcs3-smoke"}]), "smoke_tested")
        self.assertEqual(quality_of([{"build": "x", "method": "static"}]), "static")
        self.assertEqual(quality_of([]), "unverified")


class VerifyTest(unittest.TestCase):
    def _sfo(self, **kw):
        s = sfo_mod.Sfo()
        for k, v in kw.items():
            if isinstance(v, int):
                s.set_int(k, v)
            else:
                s.set_string(k, v)
        return sfo_mod.build(s)

    def test_good_save_verifies_and_lists(self):
        from ps5saves.verify import rpcs3_would_list, verify_files
        files = {
            "PARAM.SFO": self._sfo(TITLE_ID="TEST00001", CATEGORY="SD", SAVEDATA_DIRECTORY="TEST00001-DEMO01", TITLE="Demo"),
            "SAVE.DAT": b"x" * 64,
            "ICON0.PNG": b"\x89PNG\r\n\x1a\n" + b"\x00" * 8,
        }
        rep = verify_files(files, folder_name="TEST00001-DEMO01")
        self.assertTrue(rep["ok"], rep)
        self.assertTrue(rep["rpcs3_would_list"])
        self.assertTrue(rpcs3_would_list(files, "TEST00001-DEMO01")[0])

    def test_missing_category_would_not_list_in_rpcs3(self):
        from ps5saves.verify import rpcs3_would_list, verify_files
        files = {"PARAM.SFO": self._sfo(TITLE_ID="TEST00001", TITLE="Demo"), "SAVE.DAT": b"x" * 8}
        listed, reasons = rpcs3_would_list(files, "TEST00001")
        self.assertFalse(listed)
        self.assertTrue(any("CATEGORY" in r for r in reasons))
        rep = verify_files(files, folder_name="TEST00001")
        self.assertFalse(rep["ok"])
        self.assertIn("rpcs3_would_list", rep["failed"])

    def test_apollo_shape_no_title_id_key(self):
        # Mirrors a real apollo-saves PS3 entry: identity only in
        # SAVEDATA_DIRECTORY, CATEGORY=SD, PARAM.PFD present.
        with tempfile.TemporaryDirectory() as td:
            lay = Layout(Path(td) / "work")
            sfo = sfo_mod.Sfo()
            sfo.set_string("TITLE", "MotorStorm-like")
            sfo.set_string("CATEGORY", "SD")
            sfo.set_string("SAVEDATA_DIRECTORY", "BCES00006")
            sfo.set_string("SUB_TITLE", "sub")
            data = make_zip({
                "BCES00006/PARAM.SFO": sfo_mod.build(sfo),
                "BCES00006/PARAM.PFD": b"\x00" * 128,
                "BCES00006/AUTOSAVE.DAT": b"y" * 256,
            })
            m = ingest_bytes(data, "a.zip", {}, lay.db, lay.cold, lay.blobs, lay.publish)
            self.assertEqual(m["title_id"], "BCES00006")
            self.assertEqual(m["decrypt"]["state"], "needs_decrypt")
            self.assertEqual(m["folder_name"], "BCES00006")
            self.assertTrue(m["verification"]["rpcs3_would_list"])

    def test_case_collision_and_empty_payload_rejected(self):
        with tempfile.TemporaryDirectory() as td:
            lay = Layout(Path(td) / "work")
            good = self._sfo(TITLE_ID="TEST00001", CATEGORY="SD", SAVEDATA_DIRECTORY="TEST00001", TITLE="D")
            collide = make_zip({"TEST00001/PARAM.SFO": good, "TEST00001/SAVE.DAT": b"a", "TEST00001/save.dat": b"b"})
            with self.assertRaises(IngestError):
                ingest_bytes(collide, "c.zip", {}, lay.db, lay.cold, lay.blobs, lay.publish)
            empty = make_zip({"TEST00001/PARAM.SFO": good, "TEST00001/ICON0.PNG": b"\x89PNG\r\n\x1a\n"})
            with self.assertRaises(IngestError):
                ingest_bytes(empty, "e.zip", {}, lay.db, lay.cold, lay.blobs, lay.publish)

    def test_manifest_hash_tamper_detected(self):
        from ps5saves.verify import verify_files
        files = {"PARAM.SFO": self._sfo(TITLE_ID="TEST00001", CATEGORY="SD", SAVEDATA_DIRECTORY="TEST00001", TITLE="D"),
                 "SAVE.DAT": b"real payload bytes"}
        manifest = {"files": [{"path": "PARAM.SFO", "sha256": hashlib.sha256(files["PARAM.SFO"]).hexdigest()},
                              {"path": "SAVE.DAT", "sha256": "0" * 64}]}
        rep = verify_files(files, folder_name="TEST00001", manifest=manifest)
        self.assertFalse(rep["ok"])
        self.assertIn("manifest_hashes", rep["failed"])

    def test_catalog_excludes_unverified_rows_and_audits_blobs(self):
        from ps5saves.verify import verify_catalog_dir
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            lay = Layout(root / "work")
            folder = root / "TEST00001-DEMO01"
            make_demo_save(folder, "TEST00001", "TEST00001-DEMO01", "Demo", 5, 1)
            m = ingest_path(folder, {}, lay.db, lay.cold, lay.blobs, lay.publish)
            self.assertTrue(m["verification"]["ok"], m["verification"])
            out = root / "catalog"
            idx = build_catalog(lay.publish, lay.blobs, out, titles=["TEST00001"])
            self.assertEqual(idx["installable"], 1)
            audit = verify_catalog_dir(out)
            self.assertEqual(audit["installable_count"], 1)
            self.assertEqual(audit["ok_count"], 1)
            # Tamper with the published manifest: verification fails,
            # the row must drop out of installable/index.txt on rebuild.
            pub = root / "work" / "published" / "TEST00001" / f"{m['id']}.json"
            bad = json.loads(pub.read_text())
            bad["verification"] = {"ok": False, "rpcs3_would_list": False, "checks": [], "failed": ["rpcs3_would_list"]}
            bad["installable"] = False
            pub.write_text(json.dumps(bad, indent=2, sort_keys=True))
            out2 = root / "catalog2"
            idx2 = build_catalog(lay.publish, lay.blobs, out2, titles=["TEST00001"])
            self.assertEqual(idx2["installable"], 0)
            self.assertEqual(len((out2 / "index.txt").read_text().splitlines()), 1)


class PfdTest(unittest.TestCase):
    """Synthetic PFD roundtrip: build a valid PFD with the module's own
    primitives (format per apollo-patcher pfd_savedata.c), then prove
    parse/decrypt/resign/tamper-detection. Live-corpus proof against
    real Apollo saves (BCES00006 SFO-only, BLES01287 DiRT 3 payloads)
    is in docs/RESEARCH-ACCURACY.md."""
    SFID = bytes(range(16))

    def _craft(self):
        import struct as _st
        from ps5saves import pfd as pm
        sfo = demo_sfo_bytes()
        plain = b"PAYLOAD-DATA-" + bytes(range(200))
        cap, reserved, used = 4, 2, 2
        total = 96 + 24 + cap * 8 + reserved * 272 + cap * 20
        raw = bytearray(total)
        _st.pack_into(">QQ", raw, 0, pm.MAGIC, 3)
        header_key = bytes(range(0xA0, 0xB0))
        raw[16:32] = header_key
        _st.pack_into(">QQQ", raw, 96, cap, reserved, used)
        et = 96 + 24 + cap * 8

        def bucket(name):
            h = 0
            for ch in name.encode():
                h = (h * 31 + ch) & 0xFFFFFFFFFFFFFFFF
            return h % cap

        def put_entry(idx, name, key_enc, size):
            base = et + idx * 272
            _st.pack_into(">Q", raw, base, reserved)       # additional = terminator
            raw[base + 8:base + 8 + len(name)] = name.encode()
            raw[base + 80:base + 80 + 64] = key_enc
            _st.pack_into(">Q", raw, base + 264, size)
            _st.pack_into(">Q", raw, 96 + 24 + bucket(name) * 8, idx)

        skeleton = pm.PfdFile(bytes(raw)) if False else None
        # hash keys via a throwaway view over the skeleton buffer
        raw[32:96] = pm._aes_cbc(pm.SYSCON_MANAGER_KEY, header_key, bytes(64), True)
        view = pm.PfdFile(bytes(raw))
        hk_data = view.entry_hash_key("DATA.BIN", self.SFID)
        plain_key = bytes(range(16)) + bytes(48)
        data_key_enc = pm._aes_cbc(pm.SYSCON_MANAGER_KEY, hk_data[:16], plain_key, True)
        put_entry(0, "PARAM.SFO", bytes(64), len(sfo))
        put_entry(1, "DATA.BIN", data_key_enc, len(plain))
        raw[32:96] = pm._aes_cbc(pm.SYSCON_MANAGER_KEY, header_key, bytes(64), True)
        pf = pm.PfdFile(bytes(raw))
        ct = pf.encrypt_entry(pf.entry("DATA.BIN"), plain, self.SFID)
        # entry hash0 over aligned ciphertext (apfd_encrypt semantics)
        import hashlib as _hl, hmac as _hm
        base = et + 272
        raw[base + 144:base + 164] = _hm.new(hk_data, ct, _hl.sha1).digest()
        hk_sfo = pf.entry_hash_key("PARAM.SFO", None)
        raw[et + 144:et + 164] = _hm.new(hk_sfo, sfo, _hl.sha1).digest()
        final = pm.PfdFile(bytes(raw)).resign()
        return final, sfo, ct, plain

    def test_pfd_roundtrip_and_tamper(self):
        from ps5saves import pfd as pm
        blob, sfo, ct, plain = self._craft()
        pf = pm.PfdFile(blob)
        self.assertTrue(pf.verify_signatures())
        self.assertEqual(pf.protected_names(), ["DATA.BIN"])
        out, rep = pm.decrypt_save_files({"PARAM.SFO": sfo, "PARAM.PFD": blob, "DATA.BIN": ct}, lambda fn: [self.SFID])
        self.assertEqual(out["DATA.BIN"], plain)
        # Tampered ciphertext: hash0 must refuse.
        bad = bytearray(ct); bad[0] ^= 0xFF
        with self.assertRaises(pm.PfdError):
            pm.decrypt_save_files({"PARAM.SFO": sfo, "PARAM.PFD": blob, "DATA.BIN": bytes(bad)}, lambda fn: [self.SFID])
        # Tampered signature table: verification must notice.
        tam = bytearray(blob); tam[pf.est_off] ^= 0xFF
        self.assertFalse(pm.PfdFile(bytes(tam)).verify_signatures())

    def test_games_conf_lookup_rules(self):
        from ps5saves.pfd import parse_games_conf, sfid_candidates, sfid_for_file
        text = (
            "[BLUS30724/BLES01287]\nsecure_file_id:*=355398823C9C6A2F06FB946D89747571\n\n"
            "[BLUS30724PROFILE/BLES01287PROFILE]\nsecure_file_id:*=166A717AAF32DFF265F28EE3F3491A52\n\n"
            "[TEST00001]\nsecure_file_id:UNPROTECTED=554E50524F54454354454447414D4500\n"
        )
        sections = parse_games_conf(text)
        primary = sfid_for_file(sections, "BLES01287PROFILE", "5BC50A32.DAT")
        self.assertEqual(primary.hex().upper(), "166A717AAF32DFF265F28EE3F3491A52")
        cands = sfid_candidates(sections, "BLES01287PROFILE", "SECUINFO.BIN")
        self.assertEqual([c.hex().upper() for c in cands],
                         ["166A717AAF32DFF265F28EE3F3491A52", "355398823C9C6A2F06FB946D89747571"])
        self.assertEqual(sfid_for_file(sections, "TEST00001", "ANY.BIN").hex().upper(),
                         "554E50524F54454354454447414D4500")
        self.assertIsNone(sfid_for_file(sections, "ZZZZ99999", "X.BIN"))

    def test_sfo_only_pfd_is_ready(self):
        # A PFD listing only PARAM.SFO (crafted above without the DATA
        # entry by reusing the builder then trimming used=1) -> ready.
        from ps5saves import pfd as pm
        blob, sfo, _ct, _plain = self._craft()
        pf = pm.PfdFile(blob)
        raw = bytearray(blob)
        import struct as _st
        _st.pack_into(">Q", raw, 96 + 16, 1)   # used = 1 (PARAM.SFO only)
        pf1 = pm.PfdFile(bytes(raw))
        self.assertEqual(pf1.protected_names(), [])
        names, ok = pm.parse_entry_names(bytes(raw))
        self.assertTrue(ok)
        self.assertEqual(names, [])


class WebUiAndLinkTest(unittest.TestCase):
    def test_webui_only_installable_get_downloads_and_escapes(self):
        from ps5saves.webui import generate
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            lay = Layout(root / "work")
            folder = root / "TEST00001-DEMO01"
            make_demo_save(folder, "TEST00001", "TEST00001-DEMO01", "Evil <script>alert(1)</script>", 5, 1)
            ingest_path(folder, {}, lay.db, lay.cold, lay.blobs, lay.publish)
            # a needs_decrypt psu row alongside
            ingest_bytes(b"PSU\x00" + b"\x00" * 64, "x.psu", {"title_id": "TEST00009"},
                         lay.db, lay.cold, lay.blobs, lay.publish)
            out = root / "cat"
            build_catalog(lay.publish, lay.blobs, out, titles=["TEST00001", "TEST00009"])
            page = out / "index.html"
            info = generate(out, page)
            html = page.read_text()
            self.assertEqual(info["installable"], 1)
            self.assertEqual(html.count("Download save"), 1)
            self.assertIn("&lt;script&gt;", html)
            self.assertNotIn("<script>alert(1)</script>", html)
            self.assertIn("Needs Apollo decrypt", html)
            self.assertIn("wave", html)          # PS3 wave strip present

    def test_linkcheck_classifies_local_responses(self):
        import threading
        from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
        from ps5saves.linkcheck import check_url

        class H(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def _send(self, code, body=b"", ctype="text/plain"):
                self.send_response(code)
                self.send_header("Content-Type", ctype)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                if self.command != "HEAD":
                    self.wfile.write(body)

            def do_HEAD(self):
                self._send(200 if self.path != "/dead" else 404,
                           b"<html>verify you are human captcha</html>", "text/html")

            def do_GET(self):
                if self.path == "/dead":
                    self._send(404)
                elif self.path == "/wall":
                    self._send(200, b"<html>Please verify you are human. CAPTCHA required.</html>", "text/html")
                else:
                    self._send(200, b"hello")

        srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        try:
            base = f"http://127.0.0.1:{srv.server_address[1]}"
            self.assertEqual(check_url(base + "/ok")["result"], "ok")
            self.assertEqual(check_url(base + "/dead")["result"], "dead")
            self.assertEqual(check_url(base + "/wall")["result"], "captcha_wall")
        finally:
            srv.shutdown()


if __name__ == "__main__":
    unittest.main()
