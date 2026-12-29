// Catalog index + verified install (see shelf_save_index.h).

#include "shelf_save_index.h"

#include <algorithm>
#include <cstdint>
#include <cstring>
#include <filesystem>
#include <fstream>
#include <sstream>

#include <zlib.h>

namespace fs = std::filesystem;

namespace shelf
{
	namespace
	{
		std::vector<std::string> split_tabs(const std::string& line)
		{
			std::vector<std::string> out;
			size_t begin = 0;
			while (true)
			{
				const size_t tab = line.find('\t', begin);
				if (tab == std::string::npos) { out.push_back(line.substr(begin)); break; }
				out.push_back(line.substr(begin, tab - begin));
				begin = tab + 1;
			}
			return out;
		}
		std::string unescape(const std::string& s)
		{
			std::string out;
			out.reserve(s.size());
			for (size_t i = 0; i < s.size(); i++)
			{
				if (s[i] == '\\' && i + 1 < s.size())
				{
					const char c = s[++i];
					out += (c == 't') ? '\t' : (c == 'n') ? '\n' : (c == 'r') ? '\r' : c;
				}
				else out += s[i];
			}
			return out;
		}
		uint16_t rd16(const uint8_t* p) { return static_cast<uint16_t>(p[0] | (p[1] << 8)); }
		uint32_t rd32(const uint8_t* p) { return static_cast<uint32_t>(p[0]) | (static_cast<uint32_t>(p[1]) << 8) | (static_cast<uint32_t>(p[2]) << 16) | (static_cast<uint32_t>(p[3]) << 24); }
		bool exec_name(const std::string& name)
		{
			const size_t dot = name.rfind('.');
			if (dot == std::string::npos) return false;
			std::string ext = name.substr(dot);
			for (char& c : ext) c = static_cast<char>(std::tolower(static_cast<unsigned char>(c)));
			static const char* bad[] = {".exe", ".dll", ".so", ".dylib", ".elf", ".bat", ".sh", ".com", ".scr", ".msi", ".apk"};
			for (const char* b : bad)
				if (ext == b) return true;
			return false;
		}
		bool inflate_raw(const uint8_t* src, size_t src_size, std::vector<uint8_t>& out, uint32_t expect_size)
		{
			out.assign(expect_size, 0);
			z_stream zs{};
			zs.next_in = const_cast<Bytef*>(src);
			zs.avail_in = static_cast<uInt>(src_size);
			zs.next_out = out.data();
			zs.avail_out = static_cast<uInt>(expect_size);
			if (inflateInit2(&zs, -15) != Z_OK) return false;
			const int rc = inflate(&zs, Z_FINISH);
			const bool ok = (rc == Z_STREAM_END || rc == Z_OK) && zs.avail_out == 0;
			inflateEnd(&zs);
			return ok;
		}
	}

	bool load_catalog_index(const std::string& index_path, std::vector<save_entry>& out, std::string& error)
	{
		out.clear();
		std::ifstream in(index_path);
		if (!in) { error = "cannot open catalog index " + index_path; return false; }
		std::string line;
		if (!std::getline(in, line) || line != "PS5SX3-SAVES-INDEX-1")
		{
			error = "catalog index has the wrong header (expected PS5SX3-SAVES-INDEX-1)";
			return false;
		}
		int lineno = 1;
		while (std::getline(in, line))
		{
			lineno++;
			if (!line.empty() && line.back() == '\r') line.pop_back();
			if (line.empty()) continue;
			const auto cols = split_tabs(line);
			if (cols.size() < 17)
			{
				error = "catalog index line " + std::to_string(lineno) + " has " + std::to_string(cols.size()) + " columns, expected 17";
				out.clear();
				return false;
			}
			save_entry e;
			e.id = cols[0];
			e.title_id = cols[1];
			e.savedata_id = cols[2];
			e.region = cols[3];
			e.disc_serial = cols[4];
			e.game_version = cols[5];
			e.blob_sha256 = cols[6];
			e.blob_path = cols[7];
			e.size_bytes = 0;
			e.size_bytes = 0;
			{
				bool digits = !cols[8].empty();
				uint64_t v = 0;
				for (const char ch : cols[8])
				{
					if (ch < '0' || ch > '9') { digits = false; break; }
					v = v * 10 + static_cast<uint64_t>(ch - '0');
				}
				if (digits) e.size_bytes = v;
			}
			e.decrypt = parse_decrypt_state(cols[9]);
			e.verified = cols[10] == "1";
			e.verified_note = cols[11];
			e.author = unescape(cols[12]);
			e.title = unescape(cols[13]);
			e.description = unescape(cols[14]);
			if (!cols[15].empty())
			{
				size_t begin = 0;
				for (size_t i = 0; i <= cols[15].size(); i++)
				{
					if (i == cols[15].size() || cols[15][i] == ',')
					{
						e.tags.push_back(unescape(cols[15].substr(begin, i - begin)));
						begin = i + 1;
					}
				}
			}
			e.source = save_source::catalog;
			e.folder_name = e.savedata_id.empty() ? e.title_id : e.title_id + "-" + e.savedata_id;
			e.path = e.folder_name;
			out.push_back(std::move(e));
		}
		return true;
	}

	bool entry_installable(const save_entry& e)
	{
		return e.decrypt == decrypt_state::ready && !e.blob_path.empty() && e.error.empty() && is_standard_title_id(e.title_id);
	}

	bool unzip_to_dir(const std::string& zip_path, const std::string& dest_dir, bool skip_root_manifest, std::string& error)
	{
		std::vector<uint8_t> bytes;
		if (!read_file_bytes(zip_path, bytes, error)) return false;
		if (bytes.size() < 22) { error = "zip too small: " + zip_path; return false; }
		// End of central directory: scan back for PK\x05\x06.
		size_t eocd = std::string::npos;
		for (size_t i = bytes.size() - 22 + 1; i-- > 0;)
		{
			if (bytes[i] == 'P' && bytes[i + 1] == 'K' && bytes[i + 2] == 5 && bytes[i + 3] == 6) { eocd = i; break; }
			if (i == 0) break;
		}
		if (eocd == std::string::npos) { error = "zip has no end-of-central-directory record"; return false; }
		const uint16_t count = rd16(&bytes[eocd + 10]);
		const uint32_t cd_off = rd32(&bytes[eocd + 16]);
		if (count == 0 || count > 512) { error = "zip entry count out of range"; return false; }
		std::error_code ec;
		fs::create_directories(dest_dir, ec);
		size_t p = cd_off;
		uint64_t total = 0;
		for (uint16_t n = 0; n < count; n++)
		{
			if (p + 46 > bytes.size() || !(bytes[p] == 'P' && bytes[p + 1] == 'K' && bytes[p + 2] == 1 && bytes[p + 3] == 2))
			{
				error = "corrupt central directory";
				return false;
			}
			const uint16_t method = rd16(&bytes[p + 10]);
			const uint32_t comp_size = rd32(&bytes[p + 20]);
			const uint32_t uncomp_size = rd32(&bytes[p + 24]);
			const uint16_t name_len = rd16(&bytes[p + 28]);
			const uint16_t extra_len = rd16(&bytes[p + 30]);
			const uint16_t comment_len = rd16(&bytes[p + 32]);
			const uint32_t local_off = rd32(&bytes[p + 42]);
			if (p + 46 + name_len > bytes.size()) { error = "corrupt central directory entry"; return false; }
			const std::string raw_name(reinterpret_cast<const char*>(&bytes[p + 46]), name_len);
			p += 46 + name_len + extra_len + comment_len;
			if (!raw_name.empty() && raw_name.back() == '/') continue; // directory entry
			std::string name = raw_name;
			for (char& c : name) if (c == '\\') c = '/';
			if (skip_root_manifest && name == "manifest.json") continue;
			// Zip-slip + sandbox rules.
			bool bad = name.empty() || name.front() == '/' || name.find("..") != std::string::npos;
			if (exec_name(name)) bad = true;
			if (bad) { error = "unsafe zip entry refused: " + raw_name; return false; }
			total += uncomp_size;
			if (total > 512ull * 1024 * 1024) { error = "zip unpacks past the 512 MiB cap"; return false; }
			if (local_off + 30 > bytes.size() || !(bytes[local_off] == 'P' && bytes[local_off + 1] == 'K' && bytes[local_off + 2] == 3 && bytes[local_off + 3] == 4))
			{
				error = "corrupt local header for " + name;
				return false;
			}
			const uint16_t lname = rd16(&bytes[local_off + 26]);
			const uint16_t lextra = rd16(&bytes[local_off + 28]);
			const size_t data_off = static_cast<size_t>(local_off) + 30 + lname + lextra;
			if (data_off + comp_size > bytes.size()) { error = "zip entry runs past the file: " + name; return false; }
			std::vector<uint8_t> content;
			if (method == 0)
			{
				content.assign(bytes.begin() + static_cast<std::ptrdiff_t>(data_off),
							   bytes.begin() + static_cast<std::ptrdiff_t>(data_off + comp_size));
			}
			else if (method == 8)
			{
				if (!inflate_raw(&bytes[data_off], comp_size, content, uncomp_size))
				{
					error = "deflate failed for " + name;
					return false;
				}
			}
			else
			{
				error = "zip method not supported (only stored/deflate): " + name;
				return false;
			}
			const fs::path dest = fs::path(dest_dir) / name;
			fs::create_directories(dest.parent_path(), ec);
			if (!write_file_atomic(dest.string(), content, error)) return false;
		}
		return true;
	}

	bool install_catalog_blob(const std::string& blob_path, const save_entry& row, const save_dirs& dirs,
							  std::string& out_installed_path, std::string& error)
	{
		if (!entry_installable(row)) { error = "catalog row is not installable (decrypt state or identity)"; return false; }
		if (!row.blob_sha256.empty())
		{
			std::string got;
			if (!sha256_hex_file(blob_path, got, error)) return false;
			if (got != row.blob_sha256) { error = "blob sha256 mismatch: got " + got + ", index says " + row.blob_sha256; return false; }
		}
		std::error_code ec;
		const std::string staging = (fs::path(dirs.staging) / (row.title_id + "-" + row.id)).string();
		fs::remove_all(staging, ec);
		fs::create_directories(staging, ec);
		if (!unzip_to_dir(blob_path, staging, true, error))
		{
			fs::remove_all(staging, ec);
			return false;
		}
		// The save folder is the staging root, or one wrapped folder under it.
		std::string staged_root = staging;
		if (!fs::is_regular_file(fs::path(staging) / "PARAM.SFO", ec))
		{
			std::vector<fs::path> subs;
			for (const auto& e : fs::directory_iterator(staging, ec))
				if (e.is_directory(ec))
					subs.push_back(e.path());
			if (subs.size() == 1 && fs::is_regular_file(subs[0] / "PARAM.SFO", ec))
				staged_root = subs[0].string();
			else
			{
				error = "package has no PARAM.SFO at its root or in one wrapped folder";
				fs::remove_all(staging, ec);
				return false;
			}
		}
		const bool ok = install_save_folder(staged_root, row.title_id, row.savedata_id, dirs, out_installed_path, error);
		fs::remove_all(staging, ec); // leftovers (a wrapper's husk); the installed folder was moved out
		return ok;
	}
}
