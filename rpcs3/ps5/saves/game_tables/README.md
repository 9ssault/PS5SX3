# Per-game save tables

One table per title id (`<TITLEID>.json`), same shape as an editor
recipe (schema 1) plus provenance. This directory is the "big tables"
library the editor form is built from:

- **Verified tables** come out of the value finder: triangulated diffs
  and checksum discovery across snapshots, then confirmed in game.
  `source` names the method, `verified_on` names the build that loaded
  the edited save. Only those ship as installable truth.
- **Genre profiles** (`genre_profiles.json`) are search hints per genre —
  which stats to hunt first and in which encodings. They contain no
  offsets and assert nothing about any specific game.
- A table with `"confidence": "unverified"` in a field is a lead from a
  lone heuristic scan. The editor shows it greyed until a diff or an
  exact-known scan confirms it.

Adding a game: run the finder on snapshots of that game's save
(exact-known first, triangulated diff second), export with
`auto-recipe`, confirm in game, drop the JSON here. No app update.
