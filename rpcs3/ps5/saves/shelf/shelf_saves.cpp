// Local save management for the shelf (see shelf_saves.h).

#include "shelf_saves.h"

#include <algorithm>
#include <array>
#include <cctype>
#include <chrono>
#include <cstring>
#include <ctime>
#include <filesystem>
#include <fstream>
#include <sstream>

namespace fs = std::filesystem;

namespace shelf
{
	const char* decrypt_state_name(decrypt_state s)
	{
		switch (s)
		{
		case decrypt_state::ready: return "ready";
		case decrypt_state::needs_decrypt: return "needs_decrypt";
		case decrypt_state::protected_: return "protected";
		default: return "unknown";
		}
	}

	decrypt_state parse_decrypt_state(const std::string& name)
	{
		if (name == "ready") return decrypt_state::ready;
		if (name == "needs_decrypt") return decrypt_state::needs_decrypt;
		if (name == "protected") return decrypt_state::protected_;
		return decrypt_state::unknown;
	}

	bool is_standard_title_id(const std::string& id)
	{
		if (id.size() != 9) return false;
		for (size_t i = 0; i < 4; i++)
			if (!std::isupper(static_cast<unsigned char>(id[i]))) return false;
		for (size_t i = 4; i < 9; i++)
			if (!std::isdigit(static_cast<unsigned char>(id[i]))) return false;
		return true;
	}

	namespace
	{
		std::string with_slash(std::string p)
		{
			while (p.size() > 1 && p.back() == '/') p.pop_back();
			if (p.empty() || p.back() != '/') p += '/';
			return p;
		}
		std::string strip_slash(std::string p)
		{
			while (p.size() > 1 && p.back() == '/') p.pop_back();
			return p;
		}
		bool ends_with(const std::string& s, const std::string& suffix)
		{
			return s.size() >= suffix.size() && s.compare(s.size() - suffix.size(), suffix.size(), suffix) == 0;
		}
		std::string lower(std::string s)
		{
			for (char& c : s) c = static_cast<char>(std::tolower(static_cast<unsigned char>(c)));
			return s;
		}
		int64_t file_mtime(const fs::path& p)
		{
			std::error_code ec;
			const auto t = fs::last_write_time(p, ec);
			if (ec) return 0;
			// libstdc++/libc++ file clocks share the system epoch in practice;
			// a wrong epoch only shifts the displayed date, never data safety.
			return static_cast<int64_t>(std::chrono::duration_cast<std::chrono::seconds>(t.time_since_epoch()).count());
		}
		uint64_t folder_bytes(const fs::path& dir)
		{
			uint64_t total = 0;
			std::error_code ec;
			for (const auto& e : fs::recursive_directory_iterator(dir, ec))
				if (e.is_regular_file(ec))
					total += e.file_size(ec);
			return total;
		}
		std::string utc_stamp()
		{
			const std::time_t now = std::time(nullptr);
			std::tm tm{};
#if defined(_WIN32)
			gmtime_s(&tm, &now);
#else
			gmtime_r(&now, &tm);
#endif
			char buf[32];
			std::strftime(buf, sizeof(buf), "%Y%m%d-%H%M%S", &tm);
			return buf;
		}
		bool copy_folder(const std::string& src, const std::string& dst, std::string& error)
		{
			std::error_code ec;
			fs::copy(fs::path(src), fs::path(dst), fs::copy_options::recursive | fs::copy_options::overwrite_existing, ec);
			if (ec) { error = "copy failed: " + ec.message(); return false; }
			return true;
		}
		bool move_folder(const std::string& src, const std::string& dst, std::string& error)
		{
			std::error_code ec;
			fs::create_directories(fs::path(dst).parent_path(), ec);
			fs::rename(fs::path(src), fs::path(dst), ec);
			if (!ec) return true;
			// Across drives rename() fails (EXDEV): copy, verify, remove.
			if (!copy_folder(src, dst, error)) return false;
			fs::remove_all(fs::path(src), ec);
			return true;
		}
		uint32_t rd32(const uint8_t* p) { return static_cast<uint32_t>(p[0]) | (static_cast<uint32_t>(p[1]) << 8) | (static_cast<uint32_t>(p[2]) << 16) | (static_cast<uint32_t>(p[3]) << 24); }
		uint16_t rd16(const uint8_t* p) { return static_cast<uint16_t>(static_cast<uint16_t>(p[0]) | (static_cast<uint16_t>(p[1]) << 8)); }
		void wr32(std::vector<uint8_t>& out, uint32_t v) { out.push_back(static_cast<uint8_t>(v)); out.push_back(static_cast<uint8_t>(v >> 8)); out.push_back(static_cast<uint8_t>(v >> 16)); out.push_back(static_cast<uint8_t>(v >> 24)); }
		void wr16(std::vector<uint8_t>& out, uint16_t v) { out.push_back(static_cast<uint8_t>(v)); out.push_back(static_cast<uint8_t>(v >> 8)); }
		uint32_t align4(uint32_t n) { return (n + 3) & ~3u; }

		// SHA-256 (FIPS 180-4), compact standalone implementation.
		struct sha256_ctx
		{
			uint32_t h[8] = {0x6a09e667, 0xbb67ae85, 0x3c6ef372, 0xa54ff53a, 0x510e527f, 0x9b05688c, 0x1f83d9ab, 0x5be0cd19};
			uint8_t block[64] = {};
			size_t used = 0;
			uint64_t total = 0;

			static uint32_t rotr(uint32_t x, int n) { return (x >> n) | (x << (32 - n)); }
			void compress(const uint8_t* p)
			{
				static const uint32_t k[64] = {
					0x428a2f98,0x71374491,0xb5c0fbcf,0xe9b5dba5,0x3956c25b,0x59f111f1,0x923f82a4,0xab1c5ed5,
					0xd807aa98,0x12835b01,0x243185be,0x550c7dc3,0x72be5d74,0x80deb1fe,0x9bdc06a7,0xc19bf174,
					0xe49b69c1,0xefbe4786,0x0fc19dc6,0x240ca1cc,0x2de92c6f,0x4a7484aa,0x5cb0a9dc,0x76f988da,
					0x983e5152,0xa831c66d,0xb00327c8,0xbf597fc7,0xc6e00bf3,0xd5a79147,0x06ca6351,0x14292967,
					0x27b70a85,0x2e1b2138,0x4d2c6dfc,0x53380d13,0x650a7354,0x766a0abb,0x81c2c92e,0x92722c85,
					0xa2bfe8a1,0xa81a664b,0xc24b8b70,0xc76c51a3,0xd192e819,0xd6990624,0xf40e3585,0x106aa070,
					0x19a4c116,0x1e376c08,0x2748774c,0x34b0bcb5,0x391c0cb3,0x4ed8aa4a,0x5b9cca4f,0x682e6ff3,
					0x748f82ee,0x78a5636f,0x84c87814,0x8cc70208,0x90befffa,0xa4506ceb,0xbef9a3f7,0xc67178f2};
				uint32_t w[64];
				for (int i = 0; i < 16; i++) w[i] = (static_cast<uint32_t>(p[i * 4]) << 24) | (static_cast<uint32_t>(p[i * 4 + 1]) << 16) | (static_cast<uint32_t>(p[i * 4 + 2]) << 8) | p[i * 4 + 3];
				for (int i = 16; i < 64; i++)
				{
					const uint32_t s0 = rotr(w[i - 15], 7) ^ rotr(w[i - 15], 18) ^ (w[i - 15] >> 3);
					const uint32_t s1 = rotr(w[i - 2], 17) ^ rotr(w[i - 2], 19) ^ (w[i - 2] >> 10);
					w[i] = w[i - 16] + s0 + w[i - 7] + s1;
				}
				uint32_t a = h[0], b = h[1], c = h[2], d = h[3], e = h[4], f = h[5], g = h[6], hh = h[7];
				for (int i = 0; i < 64; i++)
				{
					const uint32_t S1 = rotr(e, 6) ^ rotr(e, 11) ^ rotr(e, 25);
					const uint32_t ch = (e & f) ^ (~e & g);
					const uint32_t t1 = hh + S1 + ch + k[i] + w[i];
					const uint32_t S0 = rotr(a, 2) ^ rotr(a, 13) ^ rotr(a, 22);
					const uint32_t maj = (a & b) ^ (a & c) ^ (b & c);
					const uint32_t t2 = S0 + maj;
					hh = g; g = f; f = e; e = d + t1; d = c; c = b; b = a; a = t1 + t2;
				}
				h[0] += a; h[1] += b; h[2] += c; h[3] += d; h[4] += e; h[5] += f; h[6] += g; h[7] += hh;
			}
			void update(const uint8_t* p, size_t n)
			{
				total += n;
				while (n)
				{
					const size_t take = std::min(n, 64 - used);
					std::memcpy(block + used, p, take);
					used += take; p += take; n -= take;
					if (used == 64) { compress(block); used = 0; }
				}
			}
			std::array<uint8_t, 32> finish()
			{
				const uint64_t bits = total * 8;
				uint8_t pad = 0x80;
				update(&pad, 1);
				pad = 0;
				while (used != 56) update(&pad, 1);
				uint8_t lenb[8];
				for (int i = 0; i < 8; i++) lenb[i] = static_cast<uint8_t>(bits >> (56 - i * 8));
				// bypass total counting for the length block
				std::memcpy(block + used, lenb, 8);
				compress(block);
				std::array<uint8_t, 32> out{};
				for (int i = 0; i < 8; i++)
					for (int j = 0; j < 4; j++)
						out[i * 4 + j] = static_cast<uint8_t>(h[i] >> (24 - j * 8));
				return out;
			}
		};
	}

	save_dirs derive_save_dirs(const std::string& rpcs3_root)
	{
		save_dirs d;
		const std::string clean = strip_slash(rpcs3_root);
		std::string root;
		std::string savedata;
		if (ends_with(clean, "/dev_hdd0/home/00000001/savedata"))
		{
			savedata = clean + "/";
			root = clean.substr(0, clean.size() - std::string("/dev_hdd0/home/00000001/savedata").size()) + "/";
		}
		else if (ends_with(clean, "/savedata"))
		{
			savedata = clean + "/";
			root = savedata; // unknown above savedata; saves_root nested would be wrong, caller passes rpcs3 root
		}
		else if (ends_with(clean, "/dev_hdd0"))
		{
			root = clean.substr(0, clean.size() - std::string("/dev_hdd0").size()) + "/";
			savedata = clean + "/home/00000001/savedata/";
		}
		else
		{
			root = clean + "/";
			savedata = root + "dev_hdd0/home/00000001/savedata/";
		}
		if (root == savedata) // bare savedata dir handed in: root is its savedata parent chain's top unknown; keep saves under savedata's parent
			root = savedata.substr(0, savedata.rfind('/', savedata.size() - 2) + 1);
		d.root = root;
		d.savedata = savedata;
		d.saves_root = root + "saves/";
		d.staging = d.saves_root + "staging/";
		d.backups = d.saves_root + "backups/";
		d.index_cache = d.saves_root + "index-cache/";
		d.outbox = d.saves_root + "outbox/";
		return d;
	}

	save_scan scan_saves(const std::string& savedata_dir)
	{
		save_scan scan;
		scan.savedata_dir = with_slash(savedata_dir);
		std::error_code ec;
		if (!fs::is_directory(scan.savedata_dir, ec))
		{
			scan.errors.push_back("savedata folder is not there: " + scan.savedata_dir);
			return scan;
		}
		std::vector<fs::path> dirs;
		for (const auto& e : fs::directory_iterator(scan.savedata_dir, ec))
			if (e.is_directory(ec))
				dirs.push_back(e.path());
		std::sort(dirs.begin(), dirs.end());
		for (const auto& dir : dirs)
		{
			save_entry row;
			row.folder_name = dir.filename().string();
			row.path = with_slash(dir.string());
			row.source = save_source::local;
			row.decrypt = decrypt_state::ready;
			row.size_bytes = folder_bytes(dir);
			row.modified_unix = file_mtime(dir);
			const std::string icon = (dir / "ICON0.PNG").string();
			if (fs::is_regular_file(icon, ec)) row.icon_path = icon;
			const std::string sfo_path = (dir / "PARAM.SFO").string();
			sfo_registry reg;
			std::string err;
			if (!parse_sfo_file(sfo_path, reg, err))
			{
				row.error = err;
				row.id = row.folder_name;
				// Folder-name fallback keeps the row visible (and deletable).
				const size_t dash = row.folder_name.find('-');
				if (dash != std::string::npos)
				{
					const std::string head = row.folder_name.substr(0, dash);
					if (is_standard_title_id(head)) row.title_id = head;
					row.savedata_id = row.folder_name.substr(dash + 1);
				}
				row.title = row.folder_name;
				scan.entries.push_back(std::move(row));
				scan.errors.push_back(row.folder_name + ": " + err);
				continue;
			}
			row.title_id = sfo_string(reg, "TITLE_ID");
			row.savedata_id = sfo_string(reg, "SAVEDATA_ID");
			row.savedata_directory = sfo_string(reg, "SAVEDATA_DIRECTORY");
			row.title = sfo_string(reg, "TITLE", sfo_string(reg, "SAVEDATA_TITLE", row.folder_name));
			row.subtitle = sfo_string(reg, "SUB_TITLE", sfo_string(reg, "SUBTITLE"));
			row.detail = sfo_string(reg, "DETAIL");
			row.game_version = sfo_string(reg, "APP_VERSION", sfo_string(reg, "VERSION"));
			if (row.title_id.empty() && is_standard_title_id(row.folder_name.substr(0, 9)))
				row.title_id = row.folder_name.substr(0, 9);
			// PARAM.PFD entry table is authoritative for what is encrypted
			// (Apollo/pfdtool): payload entries beyond PARAM.SFO mean the
			// payloads are console-AES-wrapped and need the Apollo layer.
			{
				const std::string pfd_path = (dir / "PARAM.PFD").string();
				std::vector<uint8_t> pfd;
				std::string perr;
				if (read_file_bytes(pfd_path, pfd, perr) && pfd.size() >= 120)
				{
					auto be64 = [&](size_t o) {
						uint64_t v = 0;
						for (int i = 0; i < 8; i++) v = (v << 8) | pfd[o + i];
						return v;
					};
					if (pfd[0] == 'P' && pfd[1] == 'F' && pfd[2] == 'D' && pfd[3] == 'B')
					{
						const uint64_t cap = be64(96), res = be64(104), used = be64(112);
						const size_t et = 96 + 24 + static_cast<size_t>(cap) * 8;
						if (cap <= 4096 && res <= 8192 && used <= res && et + static_cast<size_t>(used) * 272 <= pfd.size())
						{
							for (uint64_t i = 0; i < used; i++)
							{
								const size_t e = et + static_cast<size_t>(i) * 272 + 8;
								std::string name(reinterpret_cast<const char*>(&pfd[e]), 65);
								name.resize(name.find('\0'));
								if (name != "PARAM.SFO")
								{
									row.decrypt = decrypt_state::needs_decrypt;
									row.error = "PARAM.PFD-protected payloads: needs Apollo decrypt";
									break;
								}
							}
						}
					}
				}
			}
			row.id = row.folder_name;
			scan.entries.push_back(std::move(row));
		}
		return scan;
	}

	std::vector<save_entry> filter_saves(const std::vector<save_entry>& entries, const save_filter& filter,
										 const std::string& current_title_id,
										 const std::vector<std::string>& installed_title_ids)
	{
		const std::string needle = lower(filter.text);
		std::vector<save_entry> out;
		for (const auto& e : entries)
		{
			if (!filter.title_id.empty() && e.title_id != filter.title_id) continue;
			if (!filter.region.empty() && lower(e.region) != lower(filter.region)) continue;
			if (filter.decrypt_only_ready && e.decrypt != decrypt_state::ready) continue;
			if (filter.scope == save_scope::current_game)
			{
				if (current_title_id.empty() || e.title_id != current_title_id) continue;
			}
			else if (filter.scope == save_scope::installed)
			{
				if (std::find(installed_title_ids.begin(), installed_title_ids.end(), e.title_id) == installed_title_ids.end()) continue;
			}
			if (!needle.empty())
			{
				std::string hay = lower(e.title + " " + e.title_id + " " + e.savedata_id + " " + e.folder_name + " " + e.author + " " + e.subtitle + " " + e.detail);
				for (const auto& t : e.tags) hay += " " + lower(t);
				if (hay.find(needle) == std::string::npos) continue;
			}
			out.push_back(e);
		}
		switch (filter.sort)
		{
		case save_sort::name:
			std::stable_sort(out.begin(), out.end(), [](const save_entry& a, const save_entry& b) { return lower(a.title) < lower(b.title); });
			break;
		case save_sort::size_desc:
			std::stable_sort(out.begin(), out.end(), [](const save_entry& a, const save_entry& b) { return a.size_bytes > b.size_bytes; });
			break;
		case save_sort::recent:
		default:
			std::stable_sort(out.begin(), out.end(), [](const save_entry& a, const save_entry& b) { return a.modified_unix > b.modified_unix; });
			break;
		}
		return out;
	}

	bool backup_save(const std::string& save_path, const std::string& backups_root,
					 std::string& out_backup_path, std::string& error)
	{
		const std::string src = with_slash(save_path);
		const std::string leaf = fs::path(strip_slash(src)).filename().string();
		if (leaf.empty() || leaf == "." || leaf == "/") { error = "refusing to back up the savedata folder itself"; return false; }
		std::error_code ec;
		fs::create_directories(fs::path(backups_root) / leaf, ec);
		std::string dest = (fs::path(backups_root) / leaf / utc_stamp()).string();
		for (int n = 2; fs::exists(dest, ec); n++)
			dest = (fs::path(backups_root) / leaf / (utc_stamp() + "-" + std::to_string(n))).string();
		if (!copy_folder(src, dest, error)) return false;
		out_backup_path = with_slash(dest);
		return true;
	}

	bool delete_save(const std::string& save_path, const std::string& savedata_dir, const std::string& backups_root,
					 std::string& out_backup_path, std::string& error)
	{
		const fs::path target = fs::path(strip_slash(save_path)).lexically_normal();
		const fs::path parent = fs::path(strip_slash(savedata_dir)).lexically_normal();
		if (target.parent_path() != parent)
		{
			error = "refusing to delete outside the savedata folder: " + save_path;
			return false;
		}
		if (!backup_save(save_path, backups_root, out_backup_path, error)) return false;
		std::error_code ec;
		fs::remove_all(target, ec);
		if (ec) { error = "delete failed (backup kept at " + out_backup_path + "): " + ec.message(); return false; }
		return true;
	}

	bool restore_save(const std::string& backup_path, const std::string& savedata_dir, const std::string& backups_root,
					  std::string& error)
	{
		const std::string src = with_slash(backup_path);
		const std::string leaf = fs::path(strip_slash(src)).parent_path().filename().string().empty()
			? fs::path(strip_slash(src)).filename().string()
			: fs::path(strip_slash(src)).parent_path().filename().string();
		// backup layout: backups/<savename>/<stamp>/ -> savename is the folder to restore as
		const std::string dest_leaf = fs::path(strip_slash(src)).parent_path().filename().string();
		(void)leaf;
		if (dest_leaf.empty()) { error = "backup path has no save name: " + backup_path; return false; }
		const std::string dest = (fs::path(with_slash(savedata_dir)) / dest_leaf).string();
		std::error_code ec;
		if (fs::exists(dest, ec))
		{
			std::string ignored;
			if (!backup_save(dest, backups_root, ignored, error)) return false;
			fs::remove_all(dest, ec);
			if (ec) { error = "could not clear the way for restore: " + ec.message(); return false; }
		}
		return copy_folder(src, dest, error);
	}

	bool install_save_folder(const std::string& staged_path, const std::string& expect_title_id,
							 const std::string& expect_savedata_id, const save_dirs& dirs,
							 std::string& out_installed_path, std::string& error)
	{
		sfo_registry reg;
		if (!parse_sfo_file((fs::path(strip_slash(staged_path)) / "PARAM.SFO").string(), reg, error))
			return false;
		// Real PS3 saves name no TITLE_ID (Apollo corpus-verified): the
		// identity is SAVEDATA_DIRECTORY[:9], then the folder name.
		const std::string sdir_raw = sfo_string(reg, "SAVEDATA_DIRECTORY");
		std::string tid = sfo_string(reg, "TITLE_ID");
		if (!is_standard_title_id(tid) && sdir_raw.size() >= 9 && is_standard_title_id(sdir_raw.substr(0, 9)))
			tid = sdir_raw.substr(0, 9);
		if (!is_standard_title_id(tid))
		{
			const std::string leaf0 = fs::path(strip_slash(staged_path)).filename().string();
			if (leaf0.size() >= 9 && is_standard_title_id(leaf0.substr(0, 9)))
				tid = leaf0.substr(0, 9);
		}
		const std::string sid = sfo_string(reg, "SAVEDATA_ID");
		if (tid.empty() || !is_standard_title_id(tid)) { error = "staged PARAM.SFO has no derivable TITLE_ID (TITLE_ID/SAVEDATA_DIRECTORY/folder)"; return false; }
		if (!expect_title_id.empty() && tid != expect_title_id) { error = "TITLE_ID mismatch: staged " + tid + ", expected " + expect_title_id; return false; }
		if (!expect_savedata_id.empty() && !sid.empty() && sid != expect_savedata_id) { error = "SAVEDATA_ID mismatch: staged " + sid + ", expected " + expect_savedata_id; return false; }
		// RPCS3's PSF loader rejects SFOs outside its category list (real
		// saves carry SD) and cellSaveData then silently skips the save:
		// refuse here instead of installing a save that will not show up.
		{
			const std::string cat = sfo_string(reg, "CATEGORY");
			static const char* valid_cats[] = {"GD", "DG", "HG", "AM", "AP", "AS", "AT", "AV", "BV", "WT", "HM", "CB", "SF", "2P", "2G", "1P", "PP", "MN", "PE", "2D", "SD", "MS"};
			bool cat_ok = false;
			for (const char* v : valid_cats) if (cat == v) cat_ok = true;
			if (!cat_ok) { error = "PARAM.SFO CATEGORY '" + cat + "' is missing/invalid - RPCS3 would skip this save"; return false; }
		}
		// Payload presence: a folder holding only SFO/icon/artwork is junk.
		{
			std::error_code pec;
			size_t payload = 0;
			for (const auto& e : fs::recursive_directory_iterator(strip_slash(staged_path), pec))
			{
				if (!e.is_regular_file(pec)) continue;
				const std::string name = e.path().filename().string();
				if (name != "PARAM.SFO" && name != "PARAM.PFD" && name != "ICON0.PNG" && name != "ICON1.PAM" && name != "PIC1.PNG" && name != "SND0.AT3")
					payload++;
			}
			if (payload == 0) { error = "staged save has no payload file (only PARAM.SFO/icon/artwork)"; return false; }
		}
		// The folder the game looks for is SAVEDATA_DIRECTORY from its own
		// SFO (RPCS3 cellSaveData reads exactly that key), subject to
		// sysutil_check_name_string: A-Z/0-9/-/_ only, first char not '_',
		// fits 32 incl. NUL. Fall back to <TITLEID>-<SAVEDATA_ID>.
		auto rpcs3_name_ok = [](const std::string& n) {
			if (n.empty() || n.size() > 31 || n[0] == '_') return false;
			for (const char c : n)
				if (!((c >= 'A' && c <= 'Z') || (c >= '0' && c <= '9') || c == '-' || c == '_'))
					return false;
			return true;
		};
		std::string leaf;
		const std::string sdir = sfo_string(reg, "SAVEDATA_DIRECTORY");
		if (rpcs3_name_ok(sdir) && (sdir.size() < 9 || sdir.compare(0, 9, tid) == 0))
			leaf = sdir;
		else
		{
			const std::string cand = sid.empty() ? tid : tid + "-" + sid;
			leaf = rpcs3_name_ok(cand) ? cand : tid;
		}
		const std::string dest = (fs::path(dirs.savedata) / leaf).string();
		std::error_code ec;
		fs::create_directories(dirs.savedata, ec);
		if (fs::exists(dest, ec))
		{
			std::string ignored;
			if (!backup_save(dest, dirs.backups, ignored, error)) return false;
			fs::remove_all(dest, ec);
			if (ec) { error = "could not move the old save aside: " + ec.message(); return false; }
		}
		if (!move_folder(strip_slash(staged_path), dest, error)) return false;
		sfo_registry check;
		if (!parse_sfo_file((fs::path(dest) / "PARAM.SFO").string(), check, error))
		{
			// Roll back: put the backup back is the caller's one-liner with restore_save.
			error = "installed save does not re-read (" + error + "); restore the backup to roll back";
			return false;
		}
		out_installed_path = with_slash(dest);
		return true;
	}

	// ---- PARAM.SFO -----------------------------------------------------------

	bool parse_sfo(const std::vector<uint8_t>& bytes, sfo_registry& out, std::string& error)
	{
		out.clear();
		if (bytes.size() < 20) { error = "truncated: shorter than the PSF header"; return false; }
		if (!(bytes[0] == 0 && bytes[1] == 'P' && bytes[2] == 'S' && bytes[3] == 'F')) { error = "not a PSF file (bad magic)"; return false; }
		const uint32_t version = rd32(&bytes[4]);
		const uint32_t key_off = rd32(&bytes[8]);
		const uint32_t data_off = rd32(&bytes[12]);
		const uint32_t count = rd32(&bytes[16]);
		if (version != 0x101) { error = "unsupported PSF version"; return false; }
		if (key_off < 20 || key_off > data_off || data_off > bytes.size()) { error = "corrupt table offsets"; return false; }
		if (count > 4096) { error = "corrupt entry count"; return false; }
		if (20 + static_cast<size_t>(count) * 16 > key_off) { error = "corrupt index table"; return false; }
		for (uint32_t i = 0; i < count; i++)
		{
			const uint8_t* idx = &bytes[20 + i * 16];
			const uint16_t k_off = rd16(idx);
			const uint16_t fmt = rd16(idx + 2);
			const uint32_t plen = rd32(idx + 4);
			const uint32_t pmax = rd32(idx + 8);
			const uint32_t d_off = rd32(idx + 12);
			if (static_cast<uint32_t>(k_off) >= data_off - key_off) { error = "key offset out of range"; out.clear(); return false; }
			const char* key_begin = reinterpret_cast<const char*>(&bytes[key_off + k_off]);
			const size_t key_room = data_off - (key_off + k_off);
			size_t klen = 0;
			while (klen < key_room && key_begin[klen] != '\0') klen++;
			if (klen == key_room) { error = "unterminated key"; out.clear(); return false; }
			const std::string key(key_begin, klen);
			if (plen > pmax || static_cast<uint64_t>(data_off) + d_off + pmax > bytes.size()) { error = "entry out of range: " + key; out.clear(); return false; }
			sfo_entry e;
			e.format = fmt;
			e.max_size = pmax;
			const uint8_t* data = &bytes[data_off + d_off];
			if (fmt == 0x0404)
			{
				if (plen != 4 || pmax != 4) { error = "bad integer sizes: " + key; out.clear(); return false; }
				e.integer = rd32(data);
			}
			else if (fmt == 0x0204 || fmt == 0x0004)
			{
				std::string text(reinterpret_cast<const char*>(data), plen);
				if (fmt == 0x0204)
				{
					const size_t nul = text.find('\0');
					if (nul != std::string::npos) text.resize(nul);
				}
				e.text = std::move(text);
			}
			else
			{
				continue; // unknown format: ignored, like RPCS3
			}
			if (!out.emplace(key, std::move(e)).second) { error = "duplicate key: " + key; out.clear(); return false; }
		}
		return true;
	}

	bool parse_sfo_file(const std::string& path, sfo_registry& out, std::string& error)
	{
		std::vector<uint8_t> bytes;
		if (!read_file_bytes(path, bytes, error)) return false;
		return parse_sfo(bytes, out, error);
	}

	std::vector<uint8_t> build_sfo(const sfo_registry& reg)
	{
		std::vector<uint8_t> out;
		std::vector<uint8_t> key_blob;
		std::map<std::string, uint32_t> key_offs;
		for (const auto& [key, e] : reg)
		{
			key_offs[key] = static_cast<uint32_t>(key_blob.size());
			key_blob.insert(key_blob.end(), key.begin(), key.end());
			key_blob.push_back(0);
		}
		while (key_blob.size() % 4) key_blob.push_back(0);
		const uint32_t count = static_cast<uint32_t>(reg.size());
		const uint32_t key_off = 20 + count * 16;
		const uint32_t data_off = key_off + static_cast<uint32_t>(key_blob.size());
		out.insert(out.end(), {0, 'P', 'S', 'F'});
		wr32(out, 0x101);
		wr32(out, key_off);
		wr32(out, data_off);
		wr32(out, count);
		std::vector<uint8_t> data;
		for (const auto& [key, e] : reg)
		{
			std::vector<uint8_t> raw;
			uint32_t stored = 0;
			if (e.is_integer())
			{
				wr32(raw, e.integer);
				stored = 4;
			}
			else
			{
				raw.assign(e.text.begin(), e.text.end());
				if (e.format == 0x0204) raw.push_back(0);
				stored = std::min<uint32_t>(e.max_size, static_cast<uint32_t>(raw.size()));
				raw.resize(e.max_size, 0);
			}
			wr16(out, static_cast<uint16_t>(key_offs[key]));
			wr16(out, e.format);
			wr32(out, stored);
			wr32(out, e.is_integer() ? 4 : e.max_size);
			wr32(out, static_cast<uint32_t>(data.size()));
			data.insert(data.end(), raw.begin(), raw.end());
		}
		out.insert(out.end(), key_blob.begin(), key_blob.end());
		out.insert(out.end(), data.begin(), data.end());
		return out;
	}

	std::string sfo_string(const sfo_registry& reg, const std::string& key, const std::string& fallback)
	{
		const auto it = reg.find(key);
		if (it == reg.end() || it->second.is_integer()) return fallback;
		return it->second.text;
	}

	uint32_t sfo_integer(const sfo_registry& reg, const std::string& key, uint32_t fallback)
	{
		const auto it = reg.find(key);
		if (it == reg.end() || !it->second.is_integer()) return fallback;
		return it->second.integer;
	}

	void sfo_set_string(sfo_registry& reg, const std::string& key, const std::string& value)
	{
		auto it = reg.find(key);
		if (it != reg.end() && !it->second.is_integer())
		{
			const uint32_t need = static_cast<uint32_t>(value.size()) + (it->second.format == 0x0204 ? 1 : 0);
			if (need > it->second.max_size) it->second.max_size = align4(need);
			it->second.text = value;
			return;
		}
		sfo_entry e;
		e.format = 0x0204;
		e.max_size = std::max<uint32_t>(align4(static_cast<uint32_t>(value.size()) + 1), 4);
		e.text = value;
		reg[key] = std::move(e);
	}

	void sfo_set_integer(sfo_registry& reg, const std::string& key, uint32_t value)
	{
		sfo_entry e;
		e.format = 0x0404;
		e.max_size = 4;
		e.integer = value;
		reg[key] = e;
	}

	bool read_file_bytes(const std::string& path, std::vector<uint8_t>& out, std::string& error)
	{
		std::ifstream in(path, std::ios::binary);
		if (!in) { error = "cannot open " + path; return false; }
		in.seekg(0, std::ios::end);
		const std::streamoff size = in.tellg();
		if (size < 0) { error = "cannot size " + path; return false; }
		out.resize(static_cast<size_t>(size));
		in.seekg(0);
		if (size > 0 && !in.read(reinterpret_cast<char*>(out.data()), size)) { error = "short read on " + path; return false; }
		return true;
	}

	bool write_file_atomic(const std::string& path, const std::vector<uint8_t>& bytes, std::string& error)
	{
		const std::string tmp = path + ".tmp-save";
		{
			std::ofstream out(tmp, std::ios::binary | std::ios::trunc);
			if (!out) { error = "cannot write " + tmp; return false; }
			out.write(reinterpret_cast<const char*>(bytes.data()), static_cast<std::streamsize>(bytes.size()));
			out.flush();
			if (!out) { error = "write failed on " + tmp; return false; }
		}
		std::error_code ec;
		fs::rename(tmp, path, ec);
		if (!ec) return true;
		// Cross-device fallback: copy over, then drop the temp.
		fs::copy_file(tmp, path, fs::copy_options::overwrite_existing, ec);
		if (ec) { error = "rename/copy failed for " + path + ": " + ec.message(); return false; }
		fs::remove(tmp, ec);
		return true;
	}

	std::string sha256_hex(const uint8_t* data, size_t size)
	{
		sha256_ctx ctx;
		if (size) ctx.update(data, size);
		const auto digest = ctx.finish();
		static const char* digits = "0123456789abcdef";
		std::string out;
		out.reserve(64);
		for (const uint8_t b : digest) { out += digits[b >> 4]; out += digits[b & 15]; }
		return out;
	}

	bool sha256_hex_file(const std::string& path, std::string& out_hex, std::string& error)
	{
		std::ifstream in(path, std::ios::binary);
		if (!in) { error = "cannot open " + path; return false; }
		sha256_ctx ctx;
		std::array<char, 8192> buf;
		while (in)
		{
			in.read(buf.data(), static_cast<std::streamsize>(buf.size()));
			const std::streamsize n = in.gcount();
			if (n > 0) ctx.update(reinterpret_cast<const uint8_t*>(buf.data()), static_cast<size_t>(n));
		}
		const auto digest = ctx.finish();
		static const char* digits = "0123456789abcdef";
		out_hex.clear();
		for (const uint8_t b : digest) { out_hex += digits[b >> 4]; out_hex += digits[b & 15]; }
		return true;
	}

	std::string folder_size_string(uint64_t bytes)
	{
		const char* units[] = {"B", "KB", "MB", "GB"};
		double v = static_cast<double>(bytes);
		int u = 0;
		while (v >= 1024.0 && u < 3) { v /= 1024.0; u++; }
		if (u == 0) return std::to_string(bytes) + " B";
		std::ostringstream ss;
		ss.setf(std::ios::fixed); ss.precision(1);
		ss << v << ' ' << units[u];
		return ss.str();
	}
}
