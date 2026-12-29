// RPCS3-PS5 launcher ("the shelf"): automatic save-value finding for the
// save editor. Nobody hand-hunts hex offsets any more:
//
//   1. Exact value  - "my cash is 5000": every encoding of 5000 in every
//      payload file, ranked (aligned and u32/f32 hits first).
//   2. Snapshot diff - take a snapshot, change one thing in game, save
//      again, snapshot again: changed offsets, classified per type.
//   3. Stat heuristics - scan_stats scores plausible values as cash,
//      health, stamina, mana, level, xp, score, ammo; current+max
//      adjacent pairs (health 73 / max 100 next door) score highest.
//      Values the player reads off the screen (known) jump the queue.
//
// Confirmed candidates become recipes (candidates_to_recipes): find a
// game's cash once and it is a named "Cash" field in the editor forever.
// Payload files only - PARAM.SFO/PFD and ICON0.PNG are never scanned.
// Confidence is a ranking score, never a claim of correctness.
//
// Copyright (C) 2026 swordpdf
// SPDX-License-Identifier: GPL-2.0-only

#pragma once

#include <cstdint>
#include <map>
#include <string>
#include <vector>

#include "shelf_save_editor.h"
#include "shelf_saves.h"

namespace shelf
{
	enum class scan_type : uint8_t
	{
		u8,
		u16,
		u32,
		u64,
		i32,
		f32,
		f64,
	};

	const char* scan_type_name(scan_type t);
	size_t scan_type_size(scan_type t);
	bool parse_scan_type(const std::string& name, scan_type& out);

	struct scan_candidate
	{
		std::string file;            // payload path inside the save folder
		uint64_t offset = 0;
		scan_type type = scan_type::u32;
		std::string endian = "little";
		double value = 0;            // current decoded value
		double previous = 0;         // snapshot-diff only
		bool has_previous = false;
		std::string stat;            // cash/health/max_health/stamina/mana/level/xp/score/ammo, or empty
		double confidence = 0;       // 0..1 ranking score
		std::string note;            // why it ranked here ("pair current/max 73/100 next door")
	};

	using save_files_map = std::map<std::string, std::vector<uint8_t>>;

	struct scan_options
	{
		// type mask bits: u8=1 u16=2 u32=4 u64=8 i32=16 f32=32 f64=64
		uint32_t types = 1 | 2 | 4 | 8 | 16 | 32 | 64;
		bool both_endian = true;
		size_t max_results = 2000;
		bool include_metadata_files = false; // PARAM.SFO etc. (default: payload only)
	};

	// A snapshot of a save folder's payload files (recursive, relative
	// paths). Captured before and after an in-game change for scan_diff.
	bool capture_snapshot(const std::string& save_path, save_files_map& out, std::string& error);
	save_files_map payload_only(const save_files_map& files, bool include_metadata);

	std::vector<scan_candidate> scan_exact(const save_files_map& files, double value, const scan_options& opts,
										   const std::string& known_stat = "");
	std::vector<scan_candidate> scan_diff(const save_files_map& old_files, const save_files_map& new_files,
										  const scan_options& opts);
	// known: stat name -> value read off the screen ("cash" -> 5000).
	std::vector<scan_candidate> scan_stats(const save_files_map& files,
										   const std::map<std::string, double>& known, const scan_options& opts);

// Values in [low, high] (f32/f64): for on-screen numbers shown rounded
// (87 displayed could be 86.5..87.5 stored) and unnumbered bars.
std::vector<scan_candidate> scan_between(const save_files_map& files, double low, double high,
										 const scan_options& opts, const std::string& known_stat = "");

// Triangulated diff: candidate must change in EVERY transition between
// consecutive snapshots. expected_deltas[i] (NaN = any change) pins the
// known in-game change per transition (+250 for a purchase/sale) -
// matching every delta scores 0.97 and kills timer/clock noise.
// stable_pairs are snapshot index pairs where nothing was touched in
// game; candidates must NOT change across them (the unchanged pass).
std::vector<scan_candidate> scan_diff_multi(const std::vector<save_files_map>& snapshots,
											const std::vector<double>& expected_deltas,
											const std::vector<std::pair<size_t, size_t>>& stable_pairs,
											const scan_options& opts);

struct discovered_checksum
{
	std::string file;
	std::string type;       // crc32, crc16_ccitt, sum32, sum16, sum8, xor8
	uint64_t offset = 0;
	uint64_t length = 0;
	std::string endian = "little";
	std::string cover = "except_self";
	double confidence = 0;  // 1.0: matched every snapshot whose covered bytes differed
	int evidence = 0;       // snapshots checked
	std::string note;
};

// A stored value equal to a named checksum over the rest of the file in
// EVERY snapshot. That is conclusive enough to auto-attach the checksum
// to a generated recipe, so edits stop being rejected by the game.
std::vector<discovered_checksum> discover_checksums(const std::vector<save_files_map>& snapshots);

	// One winner per stat (highest confidence) - the one-shot auto-recipe pick.
	std::vector<scan_candidate> pick_top_per_stat(const std::vector<scan_candidate>& candidates);

	// Encode/decode one value at a candidate's offset. Bounds-checked.
	bool decode_candidate(const std::vector<uint8_t>& bytes, const scan_candidate& c, double& out, std::string& error);
	bool encode_candidate(std::vector<uint8_t>& bytes, const scan_candidate& c, double value, std::string& error);

	// Edits one candidate in <save_path>/<file>: whole-folder backup first,
	// atomic write, re-read verify. No checksum is touched - when the game
	// has a recipe, apply_recipe (which refixes checksums) is the path.
	bool apply_candidate_edit(const std::string& save_path, const scan_candidate& c, double new_value,
							  const std::string& backups_root, std::string& out_backup_path, std::string& error);

	// Confirmed candidates -> schema-1 recipes, grouped by payload file.
	// checksums_by_file: file -> discovered checksum to attach (optional).
	std::vector<save_recipe> candidates_to_recipes(const std::vector<scan_candidate>& confirmed,
												   const std::string& title_id,
												   const std::map<std::string, recipe_checksum>& checksums_by_file = {});
	std::string recipe_to_json(const save_recipe& recipe);
	bool save_recipe_file(const std::string& path, const save_recipe& recipe, std::string& error);

	std::string stat_label(const std::string& stat); // "cash" -> "Cash"
}
