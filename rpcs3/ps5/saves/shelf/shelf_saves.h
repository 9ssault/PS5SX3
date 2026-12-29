// RPCS3-PS5 launcher ("the shelf"): PS3 savedata as the saves pages show
// them, local and catalog alike (one model, one filter/search path).
//
// Local saves are the folders RPCS3 keeps under
//   <rpcs3 root>/dev_hdd0/home/00000001/savedata/<TITLEID>-<SAVEDATA_ID>/
// each holding PARAM.SFO (PSF), ICON0.PNG and the game's payload files.
// The rpcs3 root is never hardcoded: game_data_place moves it to a drive
// (see shelf_folders.h), so every path here is derived from the root the
// launcher hands in.
//
// Copyright (C) 2026 swordpdf
// SPDX-License-Identifier: GPL-2.0-only

#pragma once

#include <cstdint>
#include <map>
#include <string>
#include <vector>

namespace shelf
{
	enum class save_source : uint8_t
	{
		local,
		catalog,
	};

	enum class decrypt_state : uint8_t
	{
		ready,         // decrypted savedata folder RPCS3 loads as-is
		needs_decrypt, // signed/encrypted dump (PSU/PSV/...), not installable yet
		protected_,    // copy-protected, no known decrypt path
		unknown,
	};

	const char* decrypt_state_name(decrypt_state s);
	decrypt_state parse_decrypt_state(const std::string& name);

	struct save_entry
	{
		std::string id;            // catalog id, or folder name for local rows
		std::string title;         // PARAM.SFO TITLE (or the catalog title)
		std::string subtitle;
		std::string detail;
		std::string title_id;      // e.g. "BLUS30127"
		std::string savedata_id;   // e.g. "GAME00000"
		std::string disc_serial;   // catalog rows only ("BLUS30127" as shipped)
		std::string region;        // catalog rows only
		std::string game_version;  // catalog rows, or SFO APP_VERSION locally
		std::string folder_name;   // actual folder on disk
		std::string savedata_directory; // PARAM.SFO SAVEDATA_DIRECTORY, when present (the name the game looks for)
		std::string path;          // save folder (local), or the folder it installs to (catalog)
		std::string icon_path;     // ICON0.PNG, or empty
		std::string author;        // catalog rows
		std::string description;   // catalog rows
		std::vector<std::string> tags;
		std::string blob_sha256;   // catalog rows: the package hash
		std::string blob_path;     // catalog rows: path relative to the catalog root
		uint64_t size_bytes = 0;
		int64_t modified_unix = 0;
		save_source source = save_source::local;
		decrypt_state decrypt = decrypt_state::unknown;
		bool verified = false;     // a build has actually loaded this save
		std::string verified_note; // e.g. "verified_on=pipeline-selftest"
		std::string error;         // why this row is not installable/usable, when it is not
	};

	struct save_scan
	{
		std::string savedata_dir;
		std::vector<save_entry> entries;
		std::vector<std::string> errors; // folders skipped, with the reason
	};

	enum class save_scope : uint8_t
	{
		current_game,  // the game the shelf has selected / last launched
		installed,     // any installed game
		all,
	};

	enum class save_sort : uint8_t
	{
		recent,
		name,
		size_desc,
	};

	struct save_filter
	{
		save_scope scope = save_scope::all;
		save_sort sort = save_sort::recent;
		std::string text;                        // matched against title, ids, author, tags
		std::string title_id;                    // exact, when set (Triangle -> Saves)
		std::string region;                      // exact, when set
		bool decrypt_only_ready = false;
	};

	// The places below the rpcs3 root: savedata itself, plus this feature's
	// own folders (staging, backups, index cache, outbox for shares).
	struct save_dirs
	{
		std::string root;          // rpcs3 root, trailing '/'
		std::string savedata;      // <root>dev_hdd0/home/00000001/savedata/
		std::string saves_root;    // <root>saves/
		std::string staging;       // unpacked downloads land here first
		std::string backups;       // <saves_root>backups/
		std::string index_cache;   // <saves_root>index-cache/
		std::string outbox;        // <saves_root>outbox/ (queued shares, offline)
	};

	// rpcs3_root may be the rpcs3 root itself ("<place>/rpcs3/"), a dev_hdd0
	// folder, or the savedata folder; the trailing components are recognised
	// and never doubled.
	save_dirs derive_save_dirs(const std::string& rpcs3_root);
	save_scan scan_saves(const std::string& savedata_dir);
	std::vector<save_entry> filter_saves(const std::vector<save_entry>& entries, const save_filter& filter,
										 const std::string& current_title_id,
										 const std::vector<std::string>& installed_title_ids);

	// Folder operations. Every one refuses to touch a running game at the
	// caller's level (the launcher passes game_running), and every write is
	// preceded by a backup copy under backups_root.
	bool backup_save(const std::string& save_path, const std::string& backups_root,
					 std::string& out_backup_path, std::string& error);
	bool delete_save(const std::string& save_path, const std::string& savedata_dir, const std::string& backups_root,
					 std::string& out_backup_path, std::string& error);
	// Restores a backup (a copy; the backup itself is kept). A save sitting
	// in the way is backed up first.
	bool restore_save(const std::string& backup_path, const std::string& savedata_dir, const std::string& backups_root,
					  std::string& error);
	// Installs a validated staged folder into savedata/: PARAM.SFO is
	// re-read and its TITLE_ID/SAVEDATA_ID must match the expected values;
	// an existing folder is backed up; the move is rename(), falling back
	// to copy+remove across drives.
	bool install_save_folder(const std::string& staged_path, const std::string& expect_title_id,
							 const std::string& expect_savedata_id, const save_dirs& dirs,
							 std::string& out_installed_path, std::string& error);

	// ---- PARAM.SFO (PSF) -------------------------------------------------
	// Layout mirrors RPCS3's Loader/PSF.cpp: 20-byte header, 16-byte index
	// entries, key table padded to 4, data packed at param_max stride.
	// Formats: 0x0004 array, 0x0204 string, 0x0404 integer.
	struct sfo_entry
	{
		uint16_t format = 0x0204;
		uint32_t max_size = 0;      // param_max, the allocated stride on disk
		std::string text;           // string/array value
		uint32_t integer = 0;       // integer value
		bool is_integer() const { return format == 0x0404; }
	};

	using sfo_registry = std::map<std::string, sfo_entry>;

	bool parse_sfo(const std::vector<uint8_t>& bytes, sfo_registry& out, std::string& error);
	bool parse_sfo_file(const std::string& path, sfo_registry& out, std::string& error);
	std::vector<uint8_t> build_sfo(const sfo_registry& reg); // keys sorted, deterministic
	std::string sfo_string(const sfo_registry& reg, const std::string& key, const std::string& fallback = "");
	uint32_t sfo_integer(const sfo_registry& reg, const std::string& key, uint32_t fallback = 0);
	void sfo_set_string(sfo_registry& reg, const std::string& key, const std::string& value);
	void sfo_set_integer(sfo_registry& reg, const std::string& key, uint32_t value);

	bool read_file_bytes(const std::string& path, std::vector<uint8_t>& out, std::string& error);
	// Temp file in the same folder + rename; copies when rename crosses a drive.
	bool write_file_atomic(const std::string& path, const std::vector<uint8_t>& bytes, std::string& error);

	// ---- hashes ------------------------------------------------------------
	std::string sha256_hex(const uint8_t* data, size_t size);
	inline std::string sha256_hex(const std::vector<uint8_t>& bytes) { return sha256_hex(bytes.data(), bytes.size()); }
	bool sha256_hex_file(const std::string& path, std::string& out_hex, std::string& error);

	std::string folder_size_string(uint64_t bytes); // "1.2 MB" style, for rows
	bool is_standard_title_id(const std::string& id); // [A-Z]{4}ddddd
}
