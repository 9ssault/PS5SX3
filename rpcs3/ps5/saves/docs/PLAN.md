# PS5SX3 — Save Manager, Save Catalog, Save Editor (plan, rev 2)

Target: Swordpdf/PS5SX3 v1.0 (RPCS3 port, menu = "shelf", `rpcs3/ps5/shelf/`).
Status: plan only, nothing built. Rev 2 adds the scraping fleet and reliability design.

## Grounding (read from repo)

- Options menu (Triangle) already hosts per-game pages: Patches, Button mapping, Game version, Trophies.
- Patches are read from RPCS3 patch files + title DB by serial/version (`shelf_patches.h`, `ps5_launcher_patches.cpp`); cheats are `.ncl` files in `rpcs3/cheats/`.
- Saves live at `<data root>/rpcs3/dev_hdd0/home/00000001/savedata/` (one folder per save, `<TITLEID>-<SAVEID>`, `PARAM.SFO` + payload).
- Data root can move to USB/M.2 (`game_data_place` in `shelf_folders.h`) — never hardcode `/data/homebrew/PPSA99303`.
- PS3 saves in the wild are per-console signed/encrypted (PSU/PSV/BSD dumps or raw folders). RPCS3 loads **decrypted** savedata, so scraped archives must be normalized before they are installable.

## 1. Remote save catalog — "pull saves like patches/cheats"

- **Triangle → Saves** page beside Patches. Lists saves for the game's title ID, grouped by region/disc ID and game version, sorted by verified-working then freshness/downloads.
- Also a top-level **Saves** entry in the shelf: all installed games + "for the current game" + a search across the whole catalog.
- Backend: static repo/CDN `ps5sx3-saves`:
  - `root/index.json` (catalog version, signing key id, shard list), shards `index/<first2 of TITLEID>.json` -> per-title entry (`updated_at`, count), per-title `titles/<TITLEID>.json` -> save rows.
  - Blobs content-addressed: `blobs/sha256/<hash>.zip` (immutable).
  - Index files are signed (Ed25519; public key baked in the app) and every blob verified by sha256 before install.
- Row schema: id, title, title_id, region, disc_serial, savedata_id, game_version, size, sha256, files, slots, author, source, license/redistributable flag, `decrypt_state` (`ready` | `needs_decrypt` | `protected` | `unknown`), `verified_on` (PS5SX3 build / RPCS3 version / community votes), description/tags, downloads, report count.
- Client pull: same HTTP/cache path as the shelf's existing online data; ETag/If-None-Match, cached index in `rpcs3/saves/index-cache/`, manual Refresh, resumable blob download, offline mode shows last cache.
- Install: download -> sha256 -> unzip to staging -> validate `PARAM.SFO` (TITLE_ID/SAVEDATA_ID match the row) -> timestamped backup of existing folder (`rpcs3/saves/backups/<titleid>/<utc>/`) -> atomic move into `savedata/` -> rollback on any failure. "Replace", "Restore backup", "Report broken" on each row.

## 2. Save acquisition — scrape many sources for PS3 saves

The catalog is only as good as its corpus. Three layers: adapters -> ingest pipeline -> canonical package. Runs on a server/CI box, never on the console.

### 2.1 Source classes and adapters

One adapter per source implementing the same interface: `discover()` -> `fetch()` -> `parse()` -> raw record + file URLs. Prefer official APIs and bulk dumps over HTML scraping wherever they exist.

| class | examples (verify ToS/API per source before enabling) | adapter approach |
|---|---|---|
| Bulk archives | Archive.org items (search API: `ps3 save`, `ps3 savedata`, title IDs), public datasets | official API + sitemap; bulk download; highest yield |
| Code hosts | GitHub/GitLab repos/releases hosting save packs, BSD (Bruteforce Save Data) databases | REST/search API, releases assets |
| Save sites / DBs | GameFAQs save archive, save-database sites (e.g. save-editor.com BSD set), save-download sites | per-site HTML/JSON adapter; session/cookie where allowed; handle Cloudflare via API path or cached snapshots, not by breaking captchas |
| Mod sites | Nexus Mods and similar **where a save category exists** | official API + API key; per-source rate budget |
| Forums | NextGenUpdate, TheTechGame, Se7enSins, Digiex, PSX-Place, GBAtemp, ConsoleCrunch and kin | crawl board/topic listings, attachment extraction; many are dead -> Wayback snapshots |
| Social | Reddit (API: r/ps3homebrew, r/ps3saves, per-game subs), Discord/Telegram only via exported or bot-permitted channels | Reddit API; no credential scraping, no DMs |
| Search-engine long tail | web search API over query templates: `"<TITLEID>" save`, `"<TITLEID>" .psu`, `"<game>" PS3 セーブデータ`, `存档`, `세이브`, RU/ES/DE/FR variants, `site:` per source | scheduled queries for every uncovered title ID; follow result links into adapters |
| Regional boards | JP/CN/KR/RU forums, wikis, blogs (keyed off localized titles/title IDs) | search adapter + generic page/attachment extractor |

Discovery is **title-ID driven**: seed with a canonical PS3 title list (RPCR3 `titles.yml` + SerialStation/psdevwiki IDs) into `titles.csv`; the coverage table `(title_id, saves_found, installable)` drives the query queue. Titles with zero installable saves get the search-engine and regional adapters first. Stop rules: no new unique blobs after N queries for a title, per-source error budget hit, or ToS limit reached.

### 2.2 Politeness and provenance (non-negotiable for reliability)

- Per-source rate limit, concurrent-connection cap, identifiable user agent, robots.txt check, honor Retry-After and ToS. No paywall/login bypass, no captcha solving. Where a source forbids redistribution: store metadata + link and a `link_only` flag instead of mirroring the blob.
- Every raw record keeps: source URL, page title, fetch timestamp, adapter version, raw file sha256, submitter/author if shown.
- Takedown/removal list: `blocklist.json` (by sha256 or source URL) checked at ingest and at index build.

### 2.3 Ingest pipeline (per job)

1. **Enqueue**: `(source, url, title_hint)` from adapters into a persistent queue (SQLite/Postgres + worker pool). Checkpointed, idempotent per URL.
2. **Fetch**: backoff retries (429/5xx/network), resume, max size cap, content-type sniff, save raw to cold storage (never re-scrape when the parser improves).
3. **Unpack in a sandbox**: zip-slip path check, entry count/size limits, nested archive depth limit, reject executables/scripts, ClamAV scan, reject unknown-password archives (accept only if password is stated in the listing and recorded).
4. **Detect container**: PSU/PSV export, BSD save set, raw savedata folder, plain zip of a folder, `.sfo`-only junk.
5. **Identify**: parse `PARAM.SFO` (magic `\0PSF`, key table) -> `TITLE_ID` (`[A-Z]{4}\d{5}`), `SAVEDATA_ID` (e.g. `GAME00000`), title, detail. Resolve game name/region from the title DB. Reject anything whose SFO does not parse.
6. **Normalize/decrypt** to RPCS3-loadable state: run BSD-compatible decrypt/resign (pinned tool version, keys bundled per its license) into a work dir; detect per-game custom encryption/profile needs. Output states: `ready` (decrypted folder loads in RPCR3), `needs_decrypt` (decrypt ran but game needs a profile/patch), `protected` (copy-protected/undecryptable), `unknown`. Never claim `ready` without the verification step.
7. **Verify**: (a) static: folder layout matches `<TITLEID>-<SAVEDATA_ID>`, SFO re-parses, expected files present, size sane; (b) dynamic where feasible: headless RPCS3 smoke import in CI (`--smoke-load-save` or equivalent), else manual/community confirmation; store the exact RPCR3/PS5SX3 build in `verified_on`.
8. **Canonicalize**: package `blobs/sha256/<hash>.zip` with `manifest.json` (schema v1: identity fields, provenance, decrypt state/tool version, files+sha256, rights flag, preview icon, author) and `PARAM.SFO` copy for the listing.
9. **Dedupe**: exact by normalized content hash; near-dupe by `(title_id, region, savedata_id, game_version)` + file-list hash; keep the earliest provenance, merge download counts and mirrors.
10. **Publish**: append to per-title shard, bump `updated_at`, sign index. Batch builds (e.g. hourly/daily) so the index is never half-written; old index + blobs stay addressable.

### 2.4 Canonical package

```
manifest.json     schema_version, id, title, title_id, region, disc_serial, savedata_id,
                  game_version, author, description, tags, source{url,fetched_at,adapter},
                  rights{redistributable, license, link_only}, decrypt{tool,version,profile},
                  verified_on[{build,method}], files[{path,size,sha256}], icon
save.zip          decrypted savedata folder (<TITLEID>-<SAVEDATA_ID>/…) + ICON0.PNG
```

## 3. Live local Saves directory + filters/search

- **Saves → On this console**: rescans `savedata/` (using the `game_data_place` root) on open, refresh, and after import/edit. One card per folder: `ICON0.PNG`, game title, title ID + save ID, size, modified date, verification/source badge (`local`, `catalog`, `catalog ✓ verified`).
- Filters: **Current game** (last launched/selected), Installed games, All; region; decrypt state; sort by date/size/name.
- Search bar on the PS5 keyboard + physical keyboard: title, serial, title ID, save ID, tags.
- Actions: Export zip/USB, Restore backup, Delete (backup first), Edit, Share, Report broken, Show path.
- Local rows and catalog rows share one `save_entry` model; filters/search are identical in both views.

## 4. Add saves — import and contribute

- **Import** a folder, `.zip`, `.psu/.PSV`, or BSD set from USB/internal; run the same validation as ingest (locally, on-device where cheap: SFO parse, size cap, archive safety; decrypt only if the on-device path supports it, else mark `needs_decrypt`).
- **Share to catalog**: package the local save + metadata (title, title ID, region, version, note, author handle) and submit to the collector endpoint; offline queue in `rpcs3/saves/outbox/`. The server runs the same ingest pipeline (steps 3–8) before anything becomes visible.
- Community loop: in-app "Report broken" (build + row id, no personal data) auto-quarantines a row after a threshold, and "Works on my PS5SX3" adds a verification vote.

## 5. Simple save editor

- Opens from a local save row. v1:
  - **SFO/icon editor** — TITLE, SUBTITLE, DETAIL, slot name, `ICON0.PNG` swap; rewrite SFO tables consistently.
  - **Recipe-driven fields** — `savedata_recipes/<TITLEID>.json`: named fields (offset, int/float/flag, endianness, min/max, label) plus optional checksum fixer (CRC32/CRC16/sum) and preconditions (decrypt state, game version, file name). UI renders a short form ("Gold", "Level", "Unlock all"). New game = new recipe, no app update.
  - **Hex view + search/edit** for plain decrypted saves; compressed/unknown files are export-only.
- Rails: refuse while a game is running; auto-backup before every write; temp + atomic rename; post-write validation (size, SFO parse, checksum if recipe names one); one-tap undo.

## 6. Reliability engineering

**Acquisition**
- Per-source health table: last success, error rate, 429/403 rate, queue depth; auto-pause a source after repeated failures instead of hammering it.
- Retries: exponential backoff + jitter, max attempts, dead-letter queue with the exact error. Idempotent jobs keyed by `(adapter_version, url)`.
- Raw archive kept in cold storage; re-running the pipeline with a new adapter/normalizer never needs the source again. Every publish references the pipeline+tool versions that made it.
- Coverage is a first-class metric: target = every title in the PS3 list with at least one installable save, in priority order (RPCR3-playable titles first). Track `titles_total`, `titles_with_saves`, `saves_installable`, `needs_decrypt`, `protected`.
- Backups of the catalog DB + blobs (content-addressed = trivial integrity re-check). Rebuild the whole index from DB deterministically.

**Catalog integrity**
- Signed index (Ed25519), sha256 per blob and per file inside the manifest, schema validation in CI, no mutable blobs (content-addressed only), `blocklist.json` applied at build.
- Malware gate: ClamAV + archive-safety checks at ingest, re-scan on definition updates.
- Every row traceable: source URL, fetch time, adapter version, license/rights flag; `link_only` rows never mirrored.

**On-console install**
- Resumable download, sha256 before extraction, staging dir, backup + atomic swap, rollback on failure, free-space check before download (group saves/backups can be large on the console's storage), safe rename across USB/M.2 mounts where `rename()` fails (copy+fsync+delete fallback).
- Never write inside `savedata/` while a game is running; menu disables install actions during gameplay.
- Index cache keeps last-good copy; corrupt cache -> refetch; offline -> local manager still fully works.
- Client sends only anonymous failure stats if telemetry is on (row id + error class), respecting the app's existing opt-out.

**Verification loop**
- `verified_on` only when a build was actually tested; community votes and broken reports change rank, never delete history. A row with enough broken reports is hidden from default listing but still inspectable.

**Ops**
- Pipeline in CI/scheduled runner + a small always-on collector endpoint for in-app submissions; alerts on queue stall, index build failure, pass-rate drop, source-policy blocklist hit.
- Runbooks: re-decrypt everything (new BSD version), rebuild from cold storage, block a hash, rotate signing key.

## 7. Phasing (each phase shippable alone)

0. **Acquisition + seed corpus** — catalog schema, title list, 3–5 adapters first (Archive.org, GitHub, GameFAQs, Reddit, search-engine long tail), ingest pipeline with decrypt + validation, canonical packages, signed index. Success = N hundred installable saves across M titles and a live coverage table.
1. **Local manager** — `shelf_saves.*` scan/list/search/filter/backup/restore/delete/import/export + Saves page + Current-game chip. No network needed.
2. **Catalog pull** — index fetch/verify/cache, Triangle → Saves page, resumable verified install with backup/rollback, Report broken.
3. **Contribute** — share flow + outbox + collector endpoint feeding the same pipeline.
4. **Editor** — SFO/icon, hex view, recipe loader + 3–5 pilot recipes.
5. **Scale scraping** — remaining source adapters, regional/search-engine sweeps for uncovered titles, community verification loop.

## 8. Integration points (shelf code)

- New: `rpcs3/ps5/shelf/shelf_saves.{h,cpp}`, `shelf_save_index.{h,cpp}`, `shelf_save_editor.{h,cpp}`, `shelf_saves_recipes.*`.
- Touch: `shelf_ui.cpp` (Saves pages + Triangle row), `shelf_state.*` (current/last game), `shelf_folders.h` (`game_data_place` root), `shelf_lang_tables.inc` (8 languages), icons, `CMakeLists.txt`.
- Console-side storage: `rpcs3/saves/{staging,cache,backups,outbox,index-cache}/`.
- Server-side (separate repo `ps5sx3-saves`): adapters, queue/worker, ingest pipeline, catalog DB, index builder, static site/Release blobs.

## 9. Non-goals (v1)

- No hardware PS3 transfer and no per-game copy-protection bypass beyond the BSD decrypt/resign profile path.
- No game-memory cheats here — that stays in the .ncl cheat system.
- No user accounts; author is a free-text handle.
- No bypassing logins/paywalls/captchas on sources; no redistribution where the source forbids it (link-only rows).

## 10. Defaults chosen

- Index hosting: static signed files on GitHub Pages/Release assets + content-addressed blobs; collector endpoint only for submissions.
- Source policy: APIs/bulk first; mirror only where allowed, otherwise link-only metadata row.
- Catalog seed: scraped corpus + community submissions; no paid save services.
- Decrypt: pinned BSD-compatible tool; rows that fail become `needs_decrypt`/`protected`, never silently published as ready.

## Failure table (pipeline + install)

| symptom | cause | fix |
|---|---|---|
| source returns 403/429 bursts | rate limit / WAF | honor Retry-After, lower per-source rate, switch to API/snapshot |
| SFO fails to parse | not a PS3 save / truncated archive | reject to quarantine, log sha256 + source |
| `ready` save won't load in RPCR3 smoke | wrong decrypt profile / version mismatch | demote to `needs_decrypt`, attach game_version, open recipe task |
| blob hash mismatch on console | partial download / CDN corruption | resume/redownload, verify against signed index, re-fetch |
| install leaves save missing | rename across mounts failed | copy+fsync+delete fallback, rollback from backup |
| index signature invalid | stale/forged/mirror corruption | refetch from primary, keep last signed cache |

---

## Rev 3 addendum (2026-12-28) — research-applied accuracy + automatic value finder

Built as `ps5sx3-saves/` (shelf C++ + Python pipeline, host-verified)
and forked to the PS5SX3 fork (branch `feature/saves-manager`).
Research (psdevwiki, Apollo internals, RPCS3 `cellSaveData.cpp`,
Cheat Engine scan docs) changed the design in five places:

1. **Folder names**: install leaf is the SFO's `SAVEDATA_DIRECTORY`
   (sanitized), not a synthesized `<TITLEID>-<SAVEDATA_ID>` guess.
2. **PFD honesty**: any folder carrying `PARAM.PFD` ingests as
   `needs_decrypt` unless Apollo/BSD decrypt provenance promotes it.
   RPCS3 writes no PFD (verified in source) and records protected
   files as `*name` SFO keys, which we record but treat as plain.
3. **Quality tiers**: `smoke_tested > community > static > unverified`,
   computed from verification method, ranked in the signed index.
4. **Automatic value finder** (the editor's core): exact-known scan,
   triangulated multi-snapshot diff matching known in-game deltas
   (0.97, rejects timers), displayed-range float scan, stat
   heuristics with current/max pair detection over
   `tables/stat_tables.json` profiles, and checksum discovery
   verified across all snapshots (1.0) auto-attached to generated
   per-game recipes. Whole-file-flip guard caps diffs on
   encrypted/compressed payloads.
5. **Sources**: Apollo adapter live-verified (632 PS3 saves in their
   corpus, `link_only` by default), GameDB title seed for coverage,
   Archive.org sweep bounded after a live timeout.

Still open by design: PFD AES decrypt layer in the pipeline
(Apollo/pfdtool rules documented, plumbing ready), headless RPCS3
smoke-load for the top quality tier, shelf UI wiring per
`docs/INTEGRATION.md` (provider pattern like Patches), and real
per-game tables grown by running the finder on real snapshots.
