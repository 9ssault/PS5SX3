// Host self-test for the shelf saves code (no RPCS3/PS5 SDK needed).
// Usage: test_saves <workdir> [catalog_index.txt catalog_root]
// With a catalog it also installs a packaged blob through the real path.

#include "../shelf_saves.h"
#include "../shelf_save_index.h"
#include "../shelf_save_editor.h"
#include "../shelf_save_scanner.h"
#include "../shelf_saves_theme.h"

#include <cassert>
#include <cstring>
#include <filesystem>
#include <fstream>
#include <iostream>
#include <set>

namespace fs = std::filesystem;
using namespace shelf;

static int failures = 0;
static void check(bool ok, const std::string& what)
{
	if (!ok) { failures++; std::cout << "FAIL " << what << "\n"; }
	else std::cout << "pass " << what << "\n";
}

static void write_bytes(const fs::path& p, const std::vector<uint8_t>& b)
{
	fs::create_directories(p.parent_path());
	std::ofstream out(p, std::ios::binary);
	out.write(reinterpret_cast<const char*>(b.data()), static_cast<std::streamsize>(b.size()));
}

static std::vector<uint8_t> make_save_dat()
{
	std::vector<uint8_t> d(256, 0);
	auto put32 = [&](size_t off, uint32_t v) { for (int i = 0; i < 4; i++) d[off + i] = static_cast<uint8_t>(v >> (i * 8)); };
	put32(16, 999999); // gold
	put32(20, 99);     // level
	d[24] = 1;         // flag
	return d;
}

int main(int argc, char** argv)
{
	if (argc < 2) { std::cout << "usage: test_saves <workdir> [index.txt catalog_root]\n"; return 2; }
	const fs::path work = argv[1];
	std::error_code ec;
	fs::remove_all(work, ec);
	fs::create_directories(work);

	// SHA-256 known vector.
	const std::string abc = sha256_hex(reinterpret_cast<const uint8_t*>("abc"), 3);
	check(abc == "ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad", "sha256(\"abc\")");

	// SFO round-trip + pirate RPCS3's format facts (string 0x0204, int 0x0404).
	sfo_registry reg;
	sfo_set_string(reg, "TITLE_ID", "TEST00001");
	sfo_set_string(reg, "SAVEDATA_ID", "TEST00001-DEMO01");
	sfo_set_string(reg, "TITLE", "Demo Adventure");
	sfo_set_string(reg, "CATEGORY", "SD");
	sfo_set_integer(reg, "ATTRIBUTE", 0x2A);
	const auto sfo_bytes = build_sfo(reg);
	check(sfo_bytes.size() > 20 && sfo_bytes[0] == 0 && sfo_bytes[1] == 'P', "sfo magic");
	sfo_registry back;
	std::string err;
	check(parse_sfo(sfo_bytes, back, err), "sfo parse: " + err);
	check(sfo_string(back, "TITLE_ID") == "TEST00001", "sfo TITLE_ID");
	check(sfo_integer(back, "ATTRIBUTE") == 0x2A, "sfo integer");
	check(build_sfo(back) == sfo_bytes, "sfo rebuild is byte-identical (deterministic)");

	// Layout + a local save on disk.
	const save_dirs dirs = derive_save_dirs((work / "rpcs3").string());
	check(dirs.savedata == (work / "rpcs3/dev_hdd0/home/00000001/savedata").string() + "/", "derive savedata dir");
	const fs::path save_dir = fs::path(dirs.savedata) / "TEST00001-DEMO01";
	fs::create_directories(save_dir);
	write_bytes(save_dir / "PARAM.SFO", sfo_bytes);
	write_bytes(save_dir / "SAVE.DAT", make_save_dat());
	write_bytes(save_dir / "ICON0.PNG", {0x89, 'P', 'N', 'G'});

	const save_scan scan = scan_saves(dirs.savedata);
	check(scan.entries.size() == 1, "scan finds one save");
	check(scan.entries[0].title_id == "TEST00001" && scan.entries[0].title == "Demo Adventure", "scan fields");
	check(scan.entries[0].icon_path.find("ICON0.PNG") != std::string::npos, "icon path");

	// Filters: scope + search + sort.
	std::vector<save_entry> all = scan.entries;
	save_filter by_text; by_text.text = "adventure";
	check(filter_saves(all, by_text, "", {}).size() == 1, "text filter hits title");
	by_text.text = "nosuch";
	check(filter_saves(all, by_text, "", {}).empty(), "text filter misses cleanly");
	save_filter cur; cur.scope = save_scope::current_game;
	check(filter_saves(all, cur, "TEST00001", {}).size() == 1, "current-game scope");
	check(filter_saves(all, cur, "BLUS99999", {}).empty(), "current-game scope excludes others");

	// Recipe: load the shipped TEST00001 recipe, read, edit, verify checksum.
	save_recipe recipe;
	std::string recipe_path, rerr;
	bool have_recipe = find_recipe("recipes", "TEST00001", recipe, recipe_path, rerr);
	if (!have_recipe)
		have_recipe = find_recipe("../../recipes", "TEST00001", recipe, recipe_path, rerr);
	check(have_recipe, "recipe TEST00001 loads: " + rerr);
	std::vector<uint8_t> dat;
	check(read_file_bytes((save_dir / "SAVE.DAT").string(), dat, err), "read SAVE.DAT");
	double gold = 0;
	const recipe_field* gold_f = nullptr;
	for (const auto& f : recipe.fields) if (f.id == "gold") gold_f = &f;
	check(gold_f && recipe_read_field(dat, *gold_f, gold, err) && gold == 999999, "recipe reads gold=999999");
	std::string backup;
	check(apply_recipe(save_dir.string(), recipe, {{"gold", 12345}, {"level", 7}, {"unlocked", 0}},
					   dirs.backups, backup, err), "apply_recipe: " + err);
	check(!backup.empty() && fs::is_directory(backup), "apply made a backup");
	check(read_file_bytes((save_dir / "SAVE.DAT").string(), dat, err), "re-read SAVE.DAT");
	recipe_read_field(dat, *gold_f, gold, err);
	check(gold == 12345, "gold landed at 12345");
	check(recipe_checksum_ok(dat, recipe.checksum), "checksum verifies after edit");

	// SFO edit through the editor rails.
	check(edit_sfo_fields(save_dir.string(), {{"DETAIL", "Edited by self-test"}}, dirs.backups, backup, err),
		  "edit_sfo_fields: " + err);
	sfo_registry after;
	check(parse_sfo_file((save_dir / "PARAM.SFO").string(), after, err) &&
		  sfo_string(after, "DETAIL") == "Edited by self-test", "SFO detail landed");

	// Hex helpers.
	const std::vector<uint8_t> hay = {0, 1, 2, 3, 4, 5};
	check(find_bytes(hay, {3, 4}) == 3, "find_bytes");
	check(find_bytes(hay, {9}) == -1, "find_bytes miss");
	std::vector<uint8_t> patched = hay;
	check(patch_bytes(patched, 2, {9, 9}, err) && patched[2] == 9, "patch_bytes");
	check(!patch_bytes(patched, 5, {9, 9}, err), "patch_bytes refuses overrun");

	// Backup / delete / restore.
	std::string del_backup;
	check(backup_save(save_dir.string(), dirs.backups, backup, err), "backup_save: " + err);
	const std::string keep = backup;
	check(delete_save(save_dir.string(), dirs.savedata, dirs.backups, del_backup, err), "delete_save: " + err);
	check(!fs::exists(save_dir), "save folder gone after delete");
	check(scan_saves(dirs.savedata).entries.empty(), "scan empty after delete");
	check(restore_save(keep, dirs.savedata, dirs.backups, err), "restore_save: " + err);
	check(fs::is_regular_file(save_dir / "PARAM.SFO"), "restored save has PARAM.SFO");

	// ---- Value finder: exact, stats/pairs, between, triangulated diff, checksums ----
	{
		auto planted = [](uint32_t cash, uint32_t timer) {
			std::vector<uint8_t> d(8192);
			for (size_t i = 0; i < d.size(); i++) d[i] = static_cast<uint8_t>((i * 37 + 11) % 256);
			auto put32 = [&](size_t off, uint32_t v) { for (int i = 0; i < 4; i++) d[off + i] = static_cast<uint8_t>(v >> (i * 8)); };
			auto putf = [&](size_t off, float v) { uint32_t b; std::memcpy(&b, &v, 4); put32(off, b); };
			put32(1000, cash);
			put32(200, timer);
			putf(2000, 73.0f);
			putf(2004, 100.0f);
			putf(500, 86.7f);
			return d;
		};
		const save_files_map files{{"SAVE.DAT", planted(5000, 60)}};
		const scan_options opts;
		const auto exact = scan_exact(files, 5000, opts, "cash");
		bool exact_hit = false;
		for (const auto& c : exact) if (c.offset == 1000 && c.type == scan_type::u32 && c.endian == "little") exact_hit = true;
		check(exact_hit, "scan_exact finds cash u32le @1000");

		const auto stats = scan_stats(files, {{"cash", 5000.0}}, opts);
		bool known_top = false, pair_hit = false, max_hit = false;
		for (const auto& c : stats)
		{
			if (c.stat == "cash" && c.offset == 1000) known_top = true;
			if (c.stat == "health" && c.offset == 2000 && c.confidence >= 0.8) pair_hit = true;
			if (c.stat == "max_health" && c.offset == 2004) max_hit = true;
		}
		check(known_top, "scan_stats known cash lands @1000");
		check(pair_hit, "scan_stats health pair 73/100 detected");
		check(max_hit, "scan_stats max_health relabelled @2004");

		const auto between = scan_between(files, 86.5, 87.5, opts);
		bool between_hit = false;
		for (const auto& c : between) if (c.offset == 500 && c.type == scan_type::f32) between_hit = true;
		check(between_hit, "scan_between finds displayed 87 as f32 @500");

		const std::vector<save_files_map> snaps{{{"SAVE.DAT", planted(5000, 60)}},
												{{"SAVE.DAT", planted(5250, 120)}},
												{{"SAVE.DAT", planted(5000, 180)}}};
		const auto multi = scan_diff_multi(snaps, {250.0, -250.0}, {}, opts);
		bool multi_hit = false, timer_out = true;
		for (const auto& c : multi)
		{
			if (c.offset == 1000 && c.type == scan_type::u32 && c.confidence >= 0.97) multi_hit = true;
			if (c.offset == 200) timer_out = false;
		}
		check(multi_hit, "scan_diff_multi delta-matched cash scores >=0.97");
		check(timer_out, "scan_diff_multi rejects timer (wrong delta)");

		// Checksum discovery: crc32le @0 over the rest of the file.
		std::vector<save_files_map> cs_snaps;
		recipe_checksum spec;
		spec.enabled = true; spec.type = "crc32"; spec.offset = 0; spec.length = 4; spec.endian = "little"; spec.cover = "except_self";
		for (const uint32_t cash : {5000u, 7500u, 100u})
		{
			auto d = planted(cash, 60);
			d.resize(512);
			for (int i = 0; i < 4; i++) d[100 + i] = static_cast<uint8_t>(cash >> (i * 8)); // cash inside the kept 512 bytes
			for (int i = 0; i < 4; i++) d[i] = 0;
			check(recipe_write_checksum(d, spec, err), "plant crc32 checksum");
			cs_snaps.push_back({{"SAVE.DAT", d}});
		}
		const auto discs = discover_checksums(cs_snaps);
		bool cs_hit = false;
		for (const auto& d : discs) if (d.offset == 0 && d.type == "crc32" && d.endian == "little") cs_hit = true;
		check(cs_hit, "discover_checksums finds crc32 @0 across snapshots");

		// Auto-recipe from triangulated candidates, checksum attached.
		std::map<std::string, recipe_checksum> by_file{{"SAVE.DAT", spec}};
		const auto picked = pick_top_per_stat(multi);
		const auto recipes = candidates_to_recipes(picked, "TEST00001", by_file);
		bool recipe_ok = !recipes.empty() && recipes[0].checksum.enabled;
		for (const auto& r : recipes)
			for (const auto& f : r.fields)
				if (f.stat == "cash" && f.offset == 1000) recipe_ok = true;
		check(recipe_ok, "auto-recipe carries cash field + discovered checksum");
		check(recipe_to_json(recipes.empty() ? save_recipe{} : recipes[0]).find("\"crc32\"") != std::string::npos, "recipe JSON emits checksum");
	}

	// Install honours SAVEDATA_DIRECTORY as the folder name.
	{
		sfo_registry reg2;
		sfo_set_string(reg2, "TITLE_ID", "TEST00009");
		sfo_set_string(reg2, "SAVEDATA_ID", "WHATEVER01");
		sfo_set_string(reg2, "SAVEDATA_DIRECTORY", "TEST00009_SAVEDATA_01");
		sfo_set_string(reg2, "TITLE", "Dir Name Test");
		sfo_set_string(reg2, "CATEGORY", "SD");
		const fs::path stage = work / "stage-dirname";
		fs::create_directories(stage);
		write_bytes(stage / "PARAM.SFO", build_sfo(reg2));
		write_bytes(stage / "SAVE.DAT", {1, 2, 3});
		std::string installed;
		const bool ok = install_save_folder(stage.string(), "TEST00009", "", dirs, installed, err);
		check(ok, "install with SAVEDATA_DIRECTORY: " + err);
		check(installed.find("TEST00009_SAVEDATA_01") != std::string::npos &&
			  fs::is_regular_file(fs::path(installed) / "PARAM.SFO"), "installed under SAVEDATA_DIRECTORY leaf");
	}

	// Install refuses what RPCS3 would silently skip.
	{
		auto stage = [&](const std::string& leaf, const std::string& cat, bool payload) {
			sfo_registry r;
			sfo_set_string(r, "TITLE_ID", "TEST00008");
			sfo_set_string(r, "SAVEDATA_DIRECTORY", "TEST00008");
			sfo_set_string(r, "TITLE", "Gate Test");
			if (!cat.empty()) sfo_set_string(r, "CATEGORY", cat);
			const fs::path dir = work / leaf;
			fs::create_directories(dir);
			write_bytes(dir / "PARAM.SFO", build_sfo(r));
			if (payload) write_bytes(dir / "SAVE.DAT", {1, 2, 3});
			return dir;
		};
		std::string installed_bad;
		check(!install_save_folder(stage("stage-badcat", "XX", true).string(), "TEST00008", "", dirs, installed_bad, err),
			  "install refuses invalid CATEGORY");
		check(!install_save_folder(stage("stage-nocat", "", true).string(), "TEST00008", "", dirs, installed_bad, err),
			  "install refuses missing CATEGORY");
		check(!install_save_folder(stage("stage-nopayload", "SD", false).string(), "TEST00008", "", dirs, installed_bad, err),
			  "install refuses payload-free folder");
	}

	// PARAM.PFD scan labelling: SFO-only PFD = plain; payload entries = needs_decrypt.
	{
		auto put64be = [](std::vector<uint8_t>& b, size_t off, uint64_t v) {
			for (int i = 0; i < 8; i++) b[off + i] = static_cast<uint8_t>(v >> (56 - i * 8));
		};
		auto make_pfd = [&](bool with_payload) {
			std::vector<uint8_t> pfd(4096, 0);
			pfd[0] = 'P'; pfd[1] = 'F'; pfd[2] = 'D'; pfd[3] = 'B';
			put64be(pfd, 8, 3);                       // version
			put64be(pfd, 96, 1);                      // capacity
			put64be(pfd, 104, 2);                     // reserved
			put64be(pfd, 112, with_payload ? 2 : 1);  // used
			const size_t et = 96 + 24 + 8;
			const char* n0 = "PARAM.SFO";
			for (size_t i = 0; n0[i]; i++) pfd[et + 8 + i] = static_cast<uint8_t>(n0[i]);
			if (with_payload)
			{
				const char* n1 = "SAVE.DAT";
				for (size_t i = 0; n1[i]; i++) pfd[et + 272 + 8 + i] = static_cast<uint8_t>(n1[i]);
			}
			return pfd;
		};
		auto stage_pfd_save = [&](const std::string& leaf, bool with_payload) {
			sfo_registry r;
			sfo_set_string(r, "TITLE_ID", "TEST00007");
			sfo_set_string(r, "TITLE", "PFD Test");
			sfo_set_string(r, "CATEGORY", "SD");
			sfo_set_string(r, "SAVEDATA_DIRECTORY", leaf);
			const fs::path dir = fs::path(dirs.savedata) / leaf;
			fs::create_directories(dir);
			write_bytes(dir / "PARAM.SFO", build_sfo(r));
			write_bytes(dir / "SAVE.DAT", {1, 2, 3});
			write_bytes(dir / "PARAM.PFD", make_pfd(with_payload));
		};
		stage_pfd_save("TEST00007-PLAIN", false);
		stage_pfd_save("TEST00007-PROT", true);
		const auto s2 = scan_saves(dirs.savedata);
		decrypt_state plain_state = decrypt_state::unknown, prot_state = decrypt_state::unknown;
		for (const auto& e : s2.entries)
		{
			if (e.folder_name == "TEST00007-PLAIN") plain_state = e.decrypt;
			if (e.folder_name == "TEST00007-PROT") prot_state = e.decrypt;
		}
		check(plain_state == decrypt_state::ready, "SFO-only PFD scans as ready (plaintext payloads)");
		check(prot_state == decrypt_state::needs_decrypt, "PFD payload entries scan as needs_decrypt");
	}

	// Theme tokens compile and match the XMB palette contract.
	{
		constexpr auto accent = saves_theme::kAccent;
		check(accent.r == 0x57 && accent.g == 0xC7 && saves_theme::tier_colour(0).g == 0xE8, "saves_theme tokens");
		check(saves_theme::kRowHeight > saves_theme::kIconSize, "saves_theme layout sanity");
	}

	// Catalog: load the pipeline's index.txt and install a real blob.
	if (argc >= 4)
	{
		std::vector<save_entry> cat;
		check(load_catalog_index(argv[2], cat, err), "load_catalog_index: " + err);
		check(cat.size() >= 3, "catalog has rows");
		const save_entry* row = nullptr;
		for (const auto& e : cat) if (e.title_id == "TEST00002") row = &e;
		check(row != nullptr && entry_installable(*row), "TEST00002 row installable");
		if (row)
		{
			const std::string blob = (fs::path(argv[3]) / row->blob_path).string();
			std::string installed;
			check(install_catalog_blob(blob, *row, dirs, installed, err), "install_catalog_blob: " + err);
			check(fs::is_regular_file(fs::path(installed) / "PARAM.SFO"), "installed PARAM.SFO");
			check(!fs::exists(fs::path(installed) / "manifest.json"), "manifest.json not installed as save data");
			const auto rescan = scan_saves(dirs.savedata);
			bool found = false;
			for (const auto& e : rescan.entries) if (e.title_id == "TEST00002") found = true;
			check(found, "installed save scans back as TEST00002");
			// Tamper: wrong hash must refuse.
			save_entry bad = *row;
			bad.blob_sha256 = std::string(64, '0');
			std::string ignored;
			check(!install_catalog_blob(blob, bad, dirs, ignored, err), "hash mismatch refuses install");
		}
	}

	std::cout << (failures ? "FAILURES " : "ALL PASS ") << failures << "\n";
	return failures ? 1 : 0;
}
