# Integrating into PS5SX3 (fork tree)

Verified against Swordpdf/PS5SX3 `main` (rpcs3/ps5/CMakeLists.txt,
shelf headers, launcher sources) on 2026-12-28.

## Files

| file | goes to | notes |
|---|---|---|
| `shelf/shelf_saves.{h,cpp}` | `rpcs3/ps5/shelf/` | local scan/filter/backup/install, PARAM.SFO, SHA-256 |
| `shelf/shelf_save_index.{h,cpp}` | `rpcs3/ps5/shelf/` | catalog index.txt, zip reader (zlib), verified install |
| `shelf/shelf_save_editor.{h,cpp}` | `rpcs3/ps5/shelf/` | SFO editor, recipes, checksums, hex helpers |
| `shelf/shelf_save_scanner.{h,cpp}` | `rpcs3/ps5/shelf/` | automatic value finder (exact/diff/triangulated/stats/checksum discovery) |
| `shelf/shelf_json.{h,cpp}` | `rpcs3/ps5/shelf/` | dependency-free JSON reader for manifests/recipes |
| `pipeline/`, `recipes/`, `tables/`, `game_tables/`, `docs/`, `tools/` | `rpcs3/ps5/saves/` (this tree) | server pipeline + data; not compiled into the title |

Sync command (inside a PS5SX3 checkout, from `rpcs3/ps5/saves/`):
`make sync-upstream` copies the ten shelf files to `../shelf/`.

## Build wiring (5 lines)

In `rpcs3/ps5/CMakeLists.txt`, in the `_ps5_launcher` source list
(next to `shelf/shelf_ui.cpp`), add:

```cmake
shelf/shelf_saves.cpp
shelf/shelf_save_index.cpp
shelf/shelf_save_editor.cpp
shelf/shelf_save_scanner.cpp
shelf/shelf_json.cpp
```

Nothing else: `rpcs3_ps5` already links `3rdparty::zlib` (the zip
reader's only dependency), the code is C++17-clean and C++20 `-Werror`
clean on the host harness, and it uses only `std::filesystem` +
`<zlib.h>` beyond the standard library.

## UI wiring (the remaining human step)

Follow the Patches-page pattern (`patch_provider`/`patch_switcher`
in `shelf_ui.h`, `shelf_patches.h`):

1. `shelf_saves.h`: new `save_provider` = `std::function<save_scan(const std::string& savedata_dir)>`
   returning `scan_saves(derive_save_dirs(root).savedata)`; the
   launcher resolves `root` from `game_data_place` (never hardcoded).
2. Triangle column gains a **Saves** row beside Patches:
   - Local list from `filter_saves` with `title_id` = current game.
   - Catalog list from `load_catalog_index(index_cache/index.txt)`,
     same filter (one `save_entry` model for both).
   - Row actions map 1:1 onto `install_catalog_blob`,
     `backup_save`, `delete_save`, `restore_save`,
     `edit_sfo_fields`, `apply_recipe`, `apply_candidate_edit`.
   - Disabled while a game is running (launcher already knows).
3. Editor page: recipe form from `find_recipe(recipes_root, title_id)`
   (fields render in file order, `stat_label()` for names); Finder
   tab with the four modes (`scan_exact`, `scan_diff_multi`,
   `scan_between`, `scan_stats`), candidate table sorted by
   confidence, **Save as recipe** via `candidates_to_recipes` +
   `save_recipe_file`, checksum auto-attach when
   `discover_checksums` found one across snapshots.
4. `shelf_save_scanner` snapshot buttons: `capture_snapshot` before /
   after an in-game change (two slots), then diff.
5. Strings: add the new labels to `shelf_lang_tables.inc` (8 languages)
   following the Patches page strings.

## On-console layout (under the rpcs3 root the launcher resolves)

```
rpcs3/saves/
  staging/        unpacked catalog downloads land here first
  backups/        timestamped whole-folder backups before every write
  index-cache/    last-good signed catalog index (index.txt + index.json)
  outbox/         queued shares waiting for the collector
  recipes/        per-title editor recipes (installed + user-found)
```

## Catalog hosting

Static files, no server to babysit: `index.json` (+ `.sig`, Ed25519 —
bake the public key hex from `gen-key` into the title),
`index/<TT>.json` shards, `titles/<TITLEID>.json`, `index.txt`,
`coverage.json`, content-addressed `blobs/sha256/<2>/<sha>.zip`.
Build and sign with the pipeline (`build-catalog --sign-key`), host
anywhere static (Pages/Release assets/CDN). The console side caches
the last-good index and works fully offline against it.

## Deploying a build to the console

`tools/ftp_deploy.py --eboot <new rpcs3_ps5/eboot.bin> --execute`
backs up the current eboot (local + remote `.bak-<stamp>`), uploads
via `.part` + rename, and verifies size. It refuses paths touching
games/dev_hdd0. `--local-dir` stages feature data additively.
Dry-run (default) only lists and plans.
