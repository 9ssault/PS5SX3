# PS5SX3 Saves — manager, catalog, editor, value finder

Feature drop for PS5SX3 (Swordpdf/PS5SX3, the RPCS3 PS5 port): pull
PS3 saves like patches/cheats, manage the saves on the console, and
edit them with an automatic value finder that turns "my cash is 5000"
into a named Cash field.

```
shelf/        C++ shelf code (drop into rpcs3/ps5/shelf/, see docs/INTEGRATION.md)
  shelf_saves        scan/search/filter/backup/restore/install, PARAM.SFO, SHA-256
  shelf_save_index   signed-catalog index.txt, zip install with hash verify
  shelf_save_editor  SFO editor, recipe fields, checksums, hex helpers
  shelf_save_scanner automatic finder: exact / triangulated diff / displayed-range / stat heuristics / checksum discovery
  shelf_json         minimal JSON reader (manifests, recipes)
pipeline/     Python catalog pipeline (server/CI side, stdlib + cryptography for signing)
  adapters: Apollo saves (live), Archive.org, GitHub, Reddit, GameFAQs, search long-tail
  ingest: sandbox unpack, SFO identify, PFD-aware decrypt state, canonical packages, dedupe
recipes/      editor recipes (schema 1) — TEST00001 is the working fixture
tables/       stat search profiles (cash/health/... in 8 languages)
game_tables/  per-game tables library + genre search profiles
tools/        ftp_deploy.py — safe console deploy (backup-first, never deletes games)
docs/         INTEGRATION.md, RESEARCH-ACCURACY.md
```

## Verify everything (host, no PS5 SDK)

```bash
make test        # python pipeline tests + C++ shelf tests (incl. catalog install)
make demo        # same, after seeding the demo catalog
```

Expected: 35 python tests green, C++ self-test prints `ALL PASS`.

SDK confirmation (Prospero payload SDK, the toolchain PS5SX3 uses):

```bash
tools/sdk-check.sh --compile-only   # all shelf sources -> PS5 objects
tools/sdk-check.sh                  # + payload ELF; run via elfldr, fetch /data/ps5sx3-saves-sdk-test.txt
```

Apollo PFD layer (real-save proven):

```bash
cd pipeline
python3 -m ps5saves.cli fetch-ingest --root work/ --adapter apollo-saves \
    --title-id BLES01287 --apollo-decrypt   # downloads, decrypts, catalog-ready
python3 -m ps5saves.cli decrypt-apollo save.zip --out plain/
```

Catalog face + link audit:

```bash
python3 -m ps5saves.cli webui --catalog work/catalog --out work/catalog/index.html
python3 -m ps5saves.cli linkcheck --catalog work/catalog
python3 tools/probe_sources.py --out probe.json      # live adapter probe
```

Save verification gate:

```bash
cd pipeline
python3 -m ps5saves.cli verify-save path/to/save-or.zip
python3 -m ps5saves.cli verify-catalog ../build/demo-catalog --allow-noninstallable
```

## Pipeline quickstart

```bash
cd pipeline
python3 -m ps5saves.cli seed-demo --root work/                 # synthetic catalog
python3 -m ps5saves.cli titles-seed --out titles.csv           # canonical PS3 title list
python3 -m ps5saves.cli scrape --titles titles.csv --adapter apollo-saves --dry-run
python3 -m ps5saves.cli ingest path/to/save.zip --root work/ --author handle
python3 -m ps5saves.cli gen-key --out signing.pem
python3 -m ps5saves.cli build-catalog --root work/ --out catalog/ --titles titles.csv --sign-key signing.pem
```

## Value finder quickstart

```bash
# snapshots: save in game, change one thing, save again (3 rounds is best)
python3 -m ps5saves.cli scan-values --save save_v1/ --exact 5000 --stat cash
python3 -m ps5saves.cli diff-multi save_v1/ save_v2/ save_v3/ --delta 250,-250
python3 -m ps5saves.cli find-checksums save_v1/ save_v2/ save_v3/
python3 -m ps5saves.cli auto-recipe --save save_v1/ --title-id BLUS30127 \
    --multi save_v2/,save_v3/ --delta 250,-250 --out recipes/
```

## Ground rules baked in

- Saves are resolved from the rpcs3 root the launcher hands in
  (data may live on USB/M.2) — nothing hardcodes the install dir.
- Real PS3 exports with `PARAM.PFD` are `needs_decrypt` until an
  Apollo/BSD decrypt step promotes them; plain RPCS3 folders are
  `ready`. Folder names honour the SFO's `SAVEDATA_DIRECTORY`.
- Every write path: backup first, atomic write, re-read verify.
- Catalog index is Ed25519-signed; blobs are content-addressed and
  sha256-verified before install; backups precede every replace.
- Scraping is polite (robots, rate limits, Retry-After, API-first)
  and rights-aware (`link_only` rows are never mirrored).
