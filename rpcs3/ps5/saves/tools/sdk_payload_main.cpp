// PS5 payload self-test for the shelf saves code, built with the
// Prospero payload SDK. Runs on the console via elfldr (:9021),
// exercises the real APIs against /data/ps5sx3-saves-sdk-test/, and
// writes PASS/FAIL lines to /data/ps5sx3-saves-sdk-test.txt.
// Built by tools/sdk-check.sh; not linked into PS5SX3 itself.

#include "../shelf/shelf_saves.h"
#include "../shelf/shelf_save_editor.h"
#include "../shelf/shelf_save_scanner.h"

#include <cstdio>
#include <cstring>
#include <filesystem>
#include <fstream>
#include <vector>

namespace fs = std::filesystem;
using namespace shelf;

static std::ofstream* g_log = nullptr;
static int g_failures = 0;
static void check(bool ok, const char* what)
{
	if (g_log) *g_log << (ok ? "pass " : "FAIL ") << what << "\n";
	if (!ok) g_failures++;
	std::printf("%s %s\n", ok ? "pass" : "FAIL", what);
	fflush(stdout);
}

static void write_bytes(const fs::path& p, const std::vector<uint8_t>& b)
{
	std::error_code ec;
	fs::create_directories(p.parent_path(), ec);
	std::ofstream out(p, std::ios::binary);
	out.write(reinterpret_cast<const char*>(b.data()), static_cast<std::streamsize>(b.size()));
}

int main()
{
	std::ofstream log("/data/ps5sx3-saves-sdk-test.txt", std::ios::trunc);
	g_log = &log;
	log << "ps5sx3 saves SDK self-test\n";

	check(sha256_hex(reinterpret_cast<const uint8_t*>("abc"), 3) ==
		  "ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad", "sha256 known vector");

	const fs::path root = "/data/ps5sx3-saves-sdk-test/rpcs3";
	std::error_code ec;
	fs::remove_all("/data/ps5sx3-saves-sdk-test", ec); // only our own test dir
	fs::create_directories(root, ec);

	const save_dirs dirs = derive_save_dirs(root.string());
	check(dirs.savedata.find("dev_hdd0/home/00000001/savedata") != std::string::npos, "derive_save_dirs");

	sfo_registry reg;
	sfo_set_string(reg, "TITLE_ID", "TEST00001");
	sfo_set_string(reg, "SAVEDATA_ID", "TEST00001-DEMO01");
	sfo_set_string(reg, "TITLE", "SDK Demo");
	sfo_set_string(reg, "CATEGORY", "SD");
	sfo_set_string(reg, "SAVEDATA_DIRECTORY", "TEST00001-DEMO01");
	const auto sfo_bytes = build_sfo(reg);
	sfo_registry back;
	std::string err;
	check(parse_sfo(sfo_bytes, back, err) && sfo_string(back, "CATEGORY") == "SD", "SFO roundtrip + CATEGORY");

	const fs::path save_dir = fs::path(dirs.savedata) / "TEST00001-DEMO01";
	std::vector<uint8_t> dat(256, 0);
	for (int i = 0; i < 4; i++) dat[16 + i] = static_cast<uint8_t>(5000u >> (i * 8)); // gold
	write_bytes(save_dir / "PARAM.SFO", sfo_bytes);
	write_bytes(save_dir / "SAVE.DAT", dat);
	write_bytes(save_dir / "ICON0.PNG", {0x89, 'P', 'N', 'G', 0x0D, 0x0A, 0x1A, 0x0A});

	const save_scan scan = scan_saves(dirs.savedata);
	check(scan.entries.size() == 1 && scan.entries[0].title_id == "TEST00001", "scan_saves finds fixture");

	// Recipe file on disk, loaded and applied through the real path.
	const fs::path recipes = fs::path(dirs.saves_root) / "recipes";
	fs::create_directories(recipes, ec);
	{
		std::ofstream r(recipes / "TEST00001.json");
		r << "{\"schema\":1,\"title_id\":\"TEST00001\",\"file\":\"SAVE.DAT\","
		  << "\"checksum\":{\"type\":\"crc32\",\"offset\":0,\"length\":4,\"endian\":\"little\",\"cover\":\"except_self\"},"
		  << "\"fields\":[{\"id\":\"gold\",\"label\":\"Gold\",\"offset\":16,\"type\":\"u32\",\"endian\":\"little\",\"min\":0,\"max\":999999999,\"stat\":\"cash\"}]}";
	}
	save_recipe recipe;
	std::string rpath;
	check(find_recipe(recipes.string(), "TEST00001", recipe, rpath, err), "recipe loads on console");
	std::string backup;
	check(apply_recipe(save_dir.string(), recipe, {{"gold", 77777}}, dirs.backups, backup, err), "apply_recipe edits + checksum");
	std::vector<uint8_t> after;
	check(read_file_bytes((save_dir / "SAVE.DAT").string(), after, err) && recipe_checksum_ok(after, recipe.checksum),
		  "checksum verifies after edit");

	// Value finder over the fixture bytes.
	save_files_map files;
	check(capture_snapshot(save_dir.string(), files, err), "capture_snapshot");
	const auto hits = scan_exact(files, 77777, scan_options{}, "cash");
	bool hit = false;
	for (const auto& c : hits) if (c.offset == 16 && c.type == scan_type::u32) hit = true;
	check(hit, "scan_exact finds edited gold @16");

	// Install gate: bad CATEGORY refused.
	{
		sfo_registry bad;
		sfo_set_string(bad, "TITLE_ID", "TEST00008");
		sfo_set_string(bad, "CATEGORY", "XX");
		sfo_set_string(bad, "SAVEDATA_DIRECTORY", "TEST00008");
		const fs::path stage = fs::path(root.string()) / "stage-bad";
		write_bytes(stage / "PARAM.SFO", build_sfo(bad));
		write_bytes(stage / "SAVE.DAT", {1, 2, 3});
		std::string installed;
		check(!install_save_folder(stage.string(), "TEST00008", "", dirs, installed, err), "install refuses bad CATEGORY");
	}

	log << "RESULT " << (g_failures ? "FAIL " : "PASS ") << g_failures << " failures\n";
	log.flush();
	g_log = nullptr;
	return g_failures ? 1 : 0;
}
