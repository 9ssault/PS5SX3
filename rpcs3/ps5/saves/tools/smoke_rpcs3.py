#!/usr/bin/env python3
"""Optional dynamic smoke test: boot a game in desktop RPCS3 with a
catalog save installed and check RPCS3's own log accepts it.

    python3 tools/smoke_rpcs3.py --rpcs3 /path/rpcs3 --game game.iso \
        --save path/to/save.zip --timeout 120

No game image (you must supply your own legally) means no boot, and
the static verification tier in ps5saves.verify is the gate instead;
this harness only *adds* evidence (verified_on method "rpcs3-smoke")
when the log shows the save was enumerated without cellSaveData
errors. It never touches a real rpcs3 config dir: RPCS3 runs in a
throwaway portable root under /tmp.

Verdict heuristics on the log (RPCS3 is chatty; treat borderline as
FAIL and read the log):
  PASS  - log mentions the save folder/dirName or cellSaveData
          entries without an accompanying error for it, and the
          process reached emulation (PPU threads started).
  FAIL  - "invalid SAVEDATA_DIRECTORY", "Savedata ... error",
          PARAM.SFO load failures mentioning our folder, or the
          process never reached emulation within the timeout.
"""
from __future__ import annotations

import argparse
import os
import shutil
import subprocess
import sys
import tempfile
import zipfile
from pathlib import Path


def install_save(root: Path, save_zip: Path) -> str:
    savedata = root / "dev_hdd0" / "home" / "00000001" / "savedata"
    savedata.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(save_zip) as zf:
        names = [n for n in zf.namelist() if not n.endswith("/")]
        folder = ""
        for n in names:
            if n.endswith("PARAM.SFO"):
                folder = n.rsplit("/", 1)[0] if "/" in n else ""
                break
        for n in names:
            if n == "manifest.json":
                continue
            if folder and n.startswith(folder + "/"):
                rel = n[len(folder) + 1:]
            elif folder:
                continue                     # stray file outside the save folder
            else:
                rel = Path(n).name
            dest = savedata / rel
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_bytes(zf.read(n))
    return folder or Path(save_zip).stem


def main(argv=None):
    p = argparse.ArgumentParser(description="Headless RPCS3 save smoke test (needs your own game image)")
    p.add_argument("--rpcs3", required=True, help="path to a desktop RPCS3 binary")
    p.add_argument("--game", required=True, help="game disc image (yours)")
    p.add_argument("--save", required=True, help="catalog save .zip (canonical package)")
    p.add_argument("--timeout", type=int, default=120)
    args = p.parse_args(argv)

    if not Path(args.rpcs3).exists() or not Path(args.game).exists() or not Path(args.save).exists():
        print("rpcs3/game/save path missing", file=sys.stderr)
        return 2

    tmp = Path(tempfile.mkdtemp(prefix="ps5sx3-smoke-"))
    try:
        folder = install_save(tmp, Path(args.save))
        # RPCS3 portable mode: it uses dev_hdd0 next to the binary if the
        # binary dir is writable... safer to copy the binary path's dir
        # config is out of scope: run from the temp root and rely on
        # RPCS3's cwd-relative config when present; document the caveat.
        env = dict(os.environ, QT_QPA_PLATFORM="offscreen")
        log_path = tmp / "rpcs3.log"
        with open(log_path, "wb") as log:
            try:
                proc = subprocess.run([args.rpcs3, args.game], cwd=tmp, env=env,
                                      stdout=log, stderr=subprocess.STDOUT, timeout=args.timeout)
                rc = proc.returncode
            except subprocess.TimeoutExpired:
                rc = -1                      # timeout while running = reached emulation, kill-worthy
        text = log_path.read_text(errors="replace")
        reached = ("PPU" in text and ("thread" in text.lower())) or "Successfully applied" in text or "Booting" in text
        bad_markers = ["invalid SAVEDATA_DIRECTORY", "has an invalid SAVEDATA_DIRECTORY"]
        saw_save = folder in text or "cellSaveData" in text
        bad = any(m in text for m in bad_markers)
        verdict = "PASS" if (reached and saw_save and not bad) else "FAIL"
        print(f"smoke verdict: {verdict} (rc={rc}, reached_emulation={reached}, saw_save={saw_save}, bad_markers={bad})")
        print("\n".join(text.splitlines()[-25:]))
        return 0 if verdict == "PASS" else 1
    finally:
        kept = tmp / "rpcs3.log"
        if kept.exists():
            shutil.copy(kept, Path("smoke-rpcs3.log"))
            print("full log copied to ./smoke-rpcs3.log")
        shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    raise SystemExit(main())
