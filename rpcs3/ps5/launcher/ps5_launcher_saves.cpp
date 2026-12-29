// RPCS3-PS5: a game's saves for the shelf's Saves page (shelf_saves.h, shelf_save_index.h). The local saves come from the game data
// location's dev_hdd0/home/00000001/savedata/ (through rpcs3::utils::get_hdd0_dir(), so a moved game data folder is followed); the
// catalog rows come from the catalog index cached under the rpcs3 root's saves/ folder, filtered to the game's title id.
//
// Copyright (C) 2026 swordpdf
// SPDX-License-Identifier: GPL-2.0-only

#include "stdafx.h"
#include "ps5_launcher.h"

#include "ps5/logging/ps5_log.h"
#include "ps5/shelf/shelf_save_index.h"

#include "Emu/system_utils.hpp"
#include "Utilities/File.h"

#include <algorithm>
#include <filesystem>

namespace ps5::launcher
{
	namespace
	{
		// The rpcs3 root (the folder holding dev_hdd0/) derived from the game data location's dev_hdd0 folder.
		std::string rpcs3_root_from_hdd0()
		{
			std::string hdd0 = rpcs3::utils::get_hdd0_dir();

			while (hdd0.size() > 1 && hdd0.back() == '/')
			{
				hdd0.pop_back();
			}

			const std::string tail = "/dev_hdd0";
			if (hdd0.size() > tail.size() && hdd0.compare(hdd0.size() - tail.size(), tail.size(), tail) == 0)
			{
				return hdd0.substr(0, hdd0.size() - tail.size()) + "/";
			}

			return hdd0 + "/";
		}

		// Where the catalog index lives: the custom index cache first, then the staged catalog. First found wins.
		bool find_catalog(shelf::save_dirs& dirs, std::string& index_path, std::string& base_dir)
		{
			dirs = shelf::derive_save_dirs(rpcs3_root_from_hdd0());
			// get_hdd0_dir() already resolves to the game data location (a moved folder included); pin savedata to it directly.
			dirs.savedata = rpcs3::utils::get_hdd0_dir() + "home/00000001/savedata/";
			if (!dirs.savedata.empty() && dirs.savedata.back() != '/')
			{
				dirs.savedata += '/';
			}

			const std::string candidates[] = {
				dirs.index_cache + "index.txt",
				dirs.saves_root + "catalog/index.txt",
				dirs.saves_root + "catalog-demo/index.txt",
			};

			for (const std::string& c : candidates)
			{
				if (fs::is_file(c))
				{
					index_path = c;
					const size_t slash = c.find_last_of('/');
					base_dir = slash == std::string::npos ? std::string() : c.substr(0, slash + 1);
					return true;
				}
			}

			return false;
		}
	}

	std::vector<shelf::save_entry> game_saves_page(const shelf::game_entry& game)
	{
		std::vector<shelf::save_entry> rows;

		if (game.title_id.empty())
		{
			return rows;
		}

		shelf::save_dirs dirs;
		std::string index_path, base_dir;
		const bool have_catalog = find_catalog(dirs, index_path, base_dir);

		// Local saves first: the folders in savedata/ whose title id is this game's.
		const shelf::save_scan scan = shelf::scan_saves(dirs.savedata);

		for (const shelf::save_entry& e : scan.entries)
		{
			if (e.title_id == game.title_id)
			{
				rows.push_back(e);
			}
		}

		if (have_catalog)
		{
			std::vector<shelf::save_entry> catalog;
			std::string error;

			if (shelf::load_catalog_index(index_path, catalog, error))
			{
				for (shelf::save_entry& e : catalog)
				{
					if (e.title_id != game.title_id)
					{
						continue;
					}

					// A catalog row already installed locally (same folder name) is only listed as the local row.
					const bool installed = std::any_of(rows.begin(), rows.end(), [&](const shelf::save_entry& l) {
						return l.folder_name == e.folder_name || l.id == e.id;
					});

					if (!installed)
					{
						e.blob_path = base_dir + e.blob_path; // absolute, for the installer
						rows.push_back(std::move(e));
					}
				}
			}
		}

		return rows;
	}

	bool install_game_save(const shelf::game_entry& game, const shelf::save_entry& row, std::string& error)
	{
		if (row.source != shelf::save_source::catalog)
		{
			error = "Not a catalog save";
			return false;
		}

		if (row.title_id != game.title_id && !game.title_id.empty())
		{
			error = "Save title does not match this game";
			return false;
		}

		shelf::save_dirs dirs;
		std::string index_path, base_dir;
		find_catalog(dirs, index_path, base_dir); // populates dirs

		if (row.blob_path.empty() || !fs::is_file(row.blob_path))
		{
			error = "Catalog blob is missing";
			return false;
		}

		std::string installed;
		const bool ok = shelf::install_catalog_blob(row.blob_path, row, dirs, installed, error);

		if (ok)
		{
			ps5::log::info("SAVES", "%s: installed catalog save %s -> %s", game.title_id.c_str(), row.id.c_str(), installed.c_str());
			return true;
		}

		ps5::log::warning("SAVES", "%s: catalog save %s was not installed: %s", game.title_id.c_str(), row.id.c_str(), error.c_str());
		return false;
	}
}
