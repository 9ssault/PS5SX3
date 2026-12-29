// RPCS3-PS5 launcher ("the shelf"): the simple save editor.
//
// Three layers, safest first:
//   1. PARAM.SFO fields (title/subtitle/detail) - always safe to offer.
//   2. Recipe-driven fields: a JSON recipe per title id names typed
//      fields at byte offsets in one payload file, plus an optional
//      checksum the editor refixes after every edit. New game = new
//      recipe file (saves_recipes/), no app update.
//   3. Raw hex search/patch helpers for plain decrypted files.
//
// Every file mutation goes through backup_save + write_file_atomic and
// is re-read and re-verified before success is reported. The UI must
// refuse to open the editor while a game is running (the launcher knows;
// this code only edits files on disk).
//
// Recipe schema (JSON, schema 1):
//   {"schema":1, "title_id":"BLUS30127", "file":"SAVE.DAT",
//    "checksum":{"type":"crc32|sum32|sum16|sum8|crc16_ccitt|xor8",
//                "offset":0, "length":4, "endian":"little|big",
//                "cover":"except_self|from_offset"},
//    "fields":[{"id":"gold","label":"Gold","offset":16,"type":"u32",
//               "endian":"little","min":0,"max":999999,"help":"..."}]}
//   types: u8 u16 u32 u64 i32 f32 flag(=u8, 0/1)
//
// Copyright (C) 2026 swordpdf
// SPDX-License-Identifier: GPL-2.0-only

#pragma once

#include <cstdint>
#include <map>
#include <string>
#include <vector>

#include "shelf_saves.h"

namespace shelf
{
	struct recipe_field
	{
		std::string id;
		std::string label;
		std::string help;
		std::string type = "u32";      // u8 u16 u32 u64 i32 f32 flag
		std::string endian = "little";
		uint64_t offset = 0;
		double min_value = 0;
		double max_value = 0;
		bool has_min = false;
		bool has_max = false;
		std::string stat;              // canonical stat tag from the value finder: cash, health, max_health, stamina, mana, level, xp, score, ammo
		double confidence = 0;         // 0 when hand-written, else the finder's ranking score
	};

	struct recipe_checksum
	{
		bool enabled = false;
		std::string type = "crc32";
		uint64_t offset = 0;
		uint64_t length = 4;
		std::string endian = "little";
		std::string cover = "except_self"; // or "from_offset" (whole file from offset+length)
		uint64_t cover_offset = 0;
	};

	struct save_recipe
	{
		int schema = 0;
		std::string title_id;
		std::string file;              // payload file inside the save folder
		recipe_checksum checksum;
		std::vector<recipe_field> fields;
	};

	bool load_recipe(const std::string& path, save_recipe& out, std::string& error);
	// Finds <recipes_root>/<title_id>.json; false when the game has no recipe.
	bool find_recipe(const std::string& recipes_root, const std::string& title_id,
					 save_recipe& out, std::string& recipe_path, std::string& error);

	size_t recipe_field_size(const recipe_field& f);
	bool recipe_read_field(const std::vector<uint8_t>& file_bytes, const recipe_field& f, double& out, std::string& error);
	uint32_t recipe_checksum_value(const std::string& type, const std::vector<uint8_t>& bytes,
								   uint64_t cs_offset, uint64_t cs_length, const std::string& cover, uint64_t cover_offset);
	bool recipe_write_checksum(std::vector<uint8_t>& bytes, const recipe_checksum& cs, std::string& error);
	bool recipe_checksum_ok(const std::vector<uint8_t>& bytes, const recipe_checksum& cs);

	// Applies values (field id -> number) to <save_path>/<recipe.file>.
	// Backs the whole save folder up first, writes atomically, refixes the
	// checksum, then re-reads the file and verifies every written field
	// and the checksum before returning true.
	bool apply_recipe(const std::string& save_path, const save_recipe& recipe,
					  const std::map<std::string, double>& values,
					  const std::string& backups_root, std::string& out_backup_path, std::string& error);

	// SFO metadata edit with the same backup/atomic/verify rails.
	bool edit_sfo_fields(const std::string& save_path, const std::map<std::string, std::string>& changes,
						 const std::string& backups_root, std::string& out_backup_path, std::string& error);

	// Hex helpers for plain decrypted files.
	int64_t find_bytes(const std::vector<uint8_t>& haystack, const std::vector<uint8_t>& needle);
	bool patch_bytes(std::vector<uint8_t>& buffer, uint64_t offset, const std::vector<uint8_t>& data, std::string& error);
}
