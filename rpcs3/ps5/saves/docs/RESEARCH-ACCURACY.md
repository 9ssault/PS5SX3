# Research notes — what was verified, and what changed because of it

Sources read 2026-12-28. Each finding below is applied in code; the
"applied" line says where to check.

## PS3 save structure (ground truth)

- **Folder naming**: the directory a game looks for comes from the
  SFO's `SAVEDATA_DIRECTORY` key (e.g. `BLUS00001_savedata_01`),
  not a `<TITLEID>-<SAVEDATA_ID>` formula. Apollo's reader and
  RPCS3's own `cellSaveData.cpp` both key off it (title id = first 9
  chars). *Applied:* `install_save_folder` prefers a sanitized
  `SAVEDATA_DIRECTORY`; pipeline manifests carry `folder_name`.
  Sources: psdevwiki PARAM.SFO; bucanero/apollo-patcher
  `docs/internals/savedata.md`; RPCS3 `cellSaveData.cpp` (dirName).
- **PARAM.PFD is authoritative for what's encrypted**: its entry
  table lists protected files; a game that encrypts nothing ships a
  PFD naming only `PARAM.SFO`. Per-file AES keys derive from per-game
  `secure_file_id` entries keyed by save-directory + filename in
  apollo-patches `PS3/games.conf` (longest-prefix / first-pattern
  rules; 1803 PS3 games in the Apollo database).
  *Applied:* ingest marks any PFD-carrying folder `needs_decrypt`
  unless decrypt provenance (Apollo/BSD) says otherwise; PFD parsing
  itself is the named next pipeline step (Apollo adapter +
  pfdtool-derived layer), not guessed at.
- **RPCS3 writes no PFD and stores secure files plain** (verified in
  `cellSaveData.cpp`: writes go to memory files normally; the
  protected list is recorded as `*<filename>` integer keys in
  PARAM.SFO). So plain folders without a PFD are RPCS3-loadable
  as-is, and `*file` markers are recorded, not treated as encryption.
  *Applied:* ingest `protected_files_marked`; `ready` classification
  above. Real-PS3 encrypted saves need Apollo-in-RPCS3 decrypt
  (per RPCS3 forum workflow) or the pipeline decrypt step.
- **Apollo corpus**: bucanero/apollo-saves holds 4,834 archives
  (632 PS3 saves measured in their sweep), layout
  `PS3/games.txt` (`TITLEID=Name`), `PS3/<TITLEID>/saves.txt`
  (`<zip>=description`), zips on `master`. Apollo saves are built to
  be resigned by Apollo on a PS3.
  *Applied:* `ApolloSavesAdapter` (live-verified 2026-12-28),
  records default `link_only`, ingest as `needs_decrypt` candidates.
- **Title lists**: SerialStation (web DB, serial+region per release)
  and niemasd/GameDB-PS3 (`PS3.titles.json`, serial→name, from
  MiSTer/Redump) are the machine-usable seeds; disc-prefix→region
  table (BLUS=US, BLES=EU, BLJM=JP, BLKS=KR...) from PSDevWiki.
  *Applied:* `titles.py` + `titles-seed` CLI, region derivation in
  ingest manifests.

## Value-finding accuracy (Cheat Engine method, adapted to files)

Methodology from Cheat Engine's scan documentation (unknown initial
value → changed/increased/decreased → unchanged noise elimination →
exact refinement; don't fight unrounded readings as exact):

1. **Exact-known first** (`scan_exact`): both endians, all types,
   aligned ranked first. Confidence 0.85–0.97.
2. **Triangulated diff** (`scan_diff_multi`): changed in *every*
   transition, optionally matching the *known in-game delta* per step
   (+250 when you spend/earn) — 0.97, and it rejects timers that
   merely move. `stable_pairs` is the unchanged pass: snapshots taken
   while nothing was touched must not change.
3. **Displayed-range** (`scan_between`): a shown `87` is stored
   86.5–87.5 as f32 (or 0.87 scaled) — search the interval, not the
   integer.
4. **Stats heuristics** (`scan_stats` + `tables/stat_tables.json`):
   current/max adjacent pairs are the loudest signal (0.8); lone
   plausible ranges are leads only (≤0.4) and the editor must label
   them as such. Percent/scaled and fractional-health forms included.
5. **Checksum discovery** (`discover_checksums`): a field equal to a
   named checksum (crc32/crc16/sum/xor, except-self cover) in *every*
   snapshot is conclusive (1.0) and auto-attaches to generated
   recipes, so edits aren't rejected by the game's own integrity.
6. **Whole-file-flip guard**: if most of a file changes between
   snapshots it's encrypted/compressed — diffs there are noise;
   confidence caps at 0.6 with a warning, and the ingest pipeline
   routes such saves to the decrypt step instead of the finder.

## Catalog quality (what "verified" means now)

Tiered by evidence, computed at ingest and ranked at build:
`smoke_tested` (headless RPCS3/PS5SX3 load) > `community` (confirmed
by users) > `static` (structure/hash checks only) > `unverified`.
The signed index carries the tier per row (`quality=` in index.txt,
`quality` in JSON shards); broken-report votes demote rank, never
rewrite history. See `catalog.py:quality_of`.

## Verification gate — "a pulled save must work" (rev 4)

`pipeline/ps5saves/verify.py` simulations are taken line-by-line from
RPCS3 sources (`cellSaveData.cpp` enumeration, `sysutil_check_name_string`
charset/length, `Loader/PSF.cpp` category list), and a real
apollo-saves PS3 entry (`BCES00006`, 11 SFO keys) was run through it:
identity derives from `SAVEDATA_DIRECTORY[:9]` when `TITLE_ID` is
absent (it usually is), `CATEGORY=SD` + valid dir name ⇒
`rpcs3_would_list=True`, `PARAM.PFD` ⇒ `needs_decrypt`. Ingest hard-
rejects unparseable SFOs, underivable identity, payload-free folders,
case-colliding names (exFAT data roots) and executables; soft failures
(category/dirname) publish inspectable with `installable=False` and
are excluded from the installable index and counts. `verify-catalog`
audits every blob a built catalog would serve (hash + package +
listing simulation). The shelf mirrors the gate at install time:
bad/missing CATEGORY or payload-free folders are refused
(`install_save_folder`). An optional headless-RPCS3 boot harness
(`tools/smoke_rpcs3.py`, needs your own game image) can raise a row
to the `smoke_tested` tier from RPCS3's own log.

## SDK confirmation (rev 4)

PS5SX3's title toolchain is the open PS5_PayloadSDK (mihawk-99 fork,
pinned in `tools/ps5/setup-toolchain.sh`) + LLVM — not Sony's SDK.
`tools/sdk-check.sh` object-compiles all five shelf sources with
`prospero-clang++` (C++20) for `x86_64-sie-ps5`, links a payload
self-test ELF (`tools/sdk_payload_main.cpp`), and that ELF was run
on the live console via elfldr: **RESULT PASS (10/10)** written to
`/data/ps5sx3-saves-sdk-test.txt` and fetched back over FTP
(evidence in the workspace `evidence/ps5sx3-ftp-20261228/`).
` shelf_save_index.cpp` compiles SDK-side too; its zip path needs
`3rdparty::zlib` from the title CMake link (already present upstream),
so the payload test links the other four modules. Remaining SDK
step: full `rpcs3_ps5` title build via upstream
`tools/ps5/build-ps5.sh` (needs their toolchain download) — the
shelf sources are in its `_ps5_launcher` list on the fork branch.

## What is still honestly missing

- Full PFD decrypt/resign in the pipeline (Apollo layer): the
  decrypt-state plumbing, provenance and adapter are in; the AES
  layer itself is the next build step (apollo-patcher documents the
  format and the key-DB rules; pfdtool is the reference).
- Headless RPCS3 smoke-load in CI (the `smoke_tested` tier waits on
  a `--smoke-load-save`-equivalent harness in PS5SX3).
- Real per-game tables beyond the synthetic fixture: they come from
  running this finder on real snapshots — the machinery is the
  deliverable; the tables grow with use (`game_tables/README.md`).
