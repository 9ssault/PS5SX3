# Save editor recipes

One JSON file per title id: `<TITLEID>.json`, dropped into the recipes
folder next to the saves data root (`rpcs3/saves/recipes/` on console).
A new game is a new recipe file — no app update.

Schema 1 fields:

| key | meaning |
|---|---|
| `schema` | must be `1` |
| `title_id` | the disc/title id this recipe applies to |
| `file` | payload file inside the save folder (e.g. `SAVE.DAT`) |
| `checksum.type` | `crc32`, `crc16_ccitt`, `sum32`, `sum16`, `sum8`, `xor8` (optional block) |
| `checksum.offset` / `length` | where the checksum itself is stored |
| `checksum.endian` | `little` or `big` |
| `checksum.cover` | `except_self` (whole file minus the checksum field) or `from_offset` (from `cover_offset` to EOF) |
| `fields[].id` | stable id used by the editor UI |
| `fields[].label` / `help` | shown in the form |
| `fields[].offset` | byte offset in the payload file |
| `fields[].type` | `u8`, `u16`, `u32`, `u64`, `i32`, `f32`, `flag` |
| `fields[].endian` | `little` or `big` |
| `fields[].min` / `max` | editor-side bounds (optional) |

Safety rails in the editor: refuses out-of-range values before touching
the file, backs up the whole save folder before every edit, refixes the
checksum, writes atomically, then re-reads and verifies every field and
the checksum. Restore/undo is the backup restore on the Saves page.

`TEST00001.json` matches the synthetic demo save the pipeline seeds
(`SAVE.DAT`: gold u32le @16, level u32le @20, flag u8 @24, crc32le @0
covering everything except itself) and is what the C++ self-test edits.
