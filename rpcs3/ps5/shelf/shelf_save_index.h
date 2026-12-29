// RPCS3-PS5 launcher ("the shelf"): the remote save catalog as the shelf
// reads it. The catalog is static files built by the pipeline
// (ps5sx3-saves): a signed index.json for web/other clients, per-title
// shards, content-addressed blobs, and index.txt - the line format below,
// which the shelf parses with no JSON dependency in its hot path.
//
// index.txt format (tab-separated; free text escapes \\, \t, \n, \r):
//   line 1:  PS5SX3-SAVES-INDEX-1
//   columns: id, title_id, savedata_id, region, disc_serial, game_version,
//            sha256, blob_path (relative to the catalog root), size_bytes,
//            decrypt_state, verified(0/1), verified_note, author, title,
//            description, tags (comma list), source_url
// Only decrypted, installable (ready) rows are listed; needs_decrypt rows
// live in the JSON shards with their provenance.
//
// Copyright (C) 2026 swordpdf
// SPDX-License-Identifier: GPL-2.0-only

#pragma once

#include <string>
#include <vector>

#include "shelf_saves.h"

namespace shelf
{
	bool load_catalog_index(const std::string& index_path, std::vector<save_entry>& out, std::string& error);
	bool entry_installable(const save_entry& e);

	// Reads a .zip (stored/deflate entries, zlib) into dest_dir with the
	// same sandbox rules as the pipeline: entry/size caps, no zip-slip,
	// no executables. A root-level manifest.json is skipped when
	// skip_root_manifest (catalog packages carry one; it is not save data).
	bool unzip_to_dir(const std::string& zip_path, const std::string& dest_dir, bool skip_root_manifest, std::string& error);

	// Full catalog install: sha256 of the blob, sandbox unpack to staging,
	// PARAM.SFO validation against the row, backup of any existing save,
	// move into savedata/ (see install_save_folder).
	bool install_catalog_blob(const std::string& blob_path, const save_entry& row, const save_dirs& dirs,
							  std::string& out_installed_path, std::string& error);
}
