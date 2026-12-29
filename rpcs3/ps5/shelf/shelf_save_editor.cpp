// Simple save editor implementation (see shelf_save_editor.h).

#include "shelf_save_editor.h"

#include "shelf_json.h"

#include <algorithm>
#include <cmath>
#include <cstring>
#include <filesystem>
#include <limits>

namespace fs = std::filesystem;

namespace shelf
{
	namespace
	{
		uint16_t get16(const uint8_t* p, bool big)
		{
			return big ? static_cast<uint16_t>((p[0] << 8) | p[1]) : static_cast<uint16_t>(p[0] | (p[1] << 8));
		}
		uint32_t get32(const uint8_t* p, bool big)
		{
			if (big) return (static_cast<uint32_t>(p[0]) << 24) | (static_cast<uint32_t>(p[1]) << 16) | (static_cast<uint32_t>(p[2]) << 8) | p[3];
			return static_cast<uint32_t>(p[0]) | (static_cast<uint32_t>(p[1]) << 8) | (static_cast<uint32_t>(p[2]) << 16) | (static_cast<uint32_t>(p[3]) << 24);
		}
		uint64_t get64(const uint8_t* p, bool big)
		{
			uint64_t v = 0;
			if (big) { for (int i = 0; i < 8; i++) v = (v << 8) | p[i]; }
			else { for (int i = 0; i < 8; i++) v |= static_cast<uint64_t>(p[i]) << (i * 8); }
			return v;
		}
		void put_bytes(uint8_t* p, uint64_t v, size_t n, bool big)
		{
			if (big) { for (size_t i = 0; i < n; i++) p[i] = static_cast<uint8_t>(v >> ((n - 1 - i) * 8)); }
			else { for (size_t i = 0; i < n; i++) p[i] = static_cast<uint8_t>(v >> (i * 8)); }
		}
		uint32_t crc32_of(const uint8_t* p, size_t n)
		{
			uint32_t crc = 0xFFFFFFFFu;
			for (size_t i = 0; i < n; i++)
			{
				crc ^= p[i];
				for (int k = 0; k < 8; k++)
					crc = (crc >> 1) ^ (0xEDB88320u & (0u - (crc & 1u)));
			}
			return crc ^ 0xFFFFFFFFu;
		}
		uint16_t crc16_ccitt(const uint8_t* p, size_t n)
		{
			uint16_t crc = 0xFFFF;
			for (size_t i = 0; i < n; i++)
			{
				crc ^= static_cast<uint16_t>(p[i] << 8);
				for (int k = 0; k < 8; k++)
					crc = (crc & 0x8000) ? static_cast<uint16_t>((crc << 1) ^ 0x1021) : static_cast<uint16_t>(crc << 1);
			}
			return crc;
		}
		void covered_ranges(const recipe_checksum& cs, size_t file_size,
							std::vector<std::pair<size_t, size_t>>& ranges)
		{
			ranges.clear();
			if (cs.cover == "from_offset")
			{
				const size_t begin = static_cast<size_t>(std::min<uint64_t>(cs.cover_offset, file_size));
				ranges.emplace_back(begin, file_size);
				return;
			}
			// except_self: everything before the checksum field, then after it
			ranges.emplace_back(0, static_cast<size_t>(std::min<uint64_t>(cs.offset, file_size)));
			const size_t after = static_cast<size_t>(std::min<uint64_t>(cs.offset + cs.length, file_size));
			if (after < file_size) ranges.emplace_back(after, file_size);
		}
	}

	size_t recipe_field_size(const recipe_field& f)
	{
		if (f.type == "u8" || f.type == "flag") return 1;
		if (f.type == "u16") return 2;
		if (f.type == "u32" || f.type == "i32" || f.type == "f32") return 4;
		if (f.type == "u64") return 8;
		return 0;
	}

	bool load_recipe(const std::string& path, save_recipe& out, std::string& error)
	{
		json_value root;
		if (!parse_json_file(path, root, error)) return false;
		if (!root.is_object()) { error = "recipe is not an object: " + path; return false; }
		out = save_recipe{};
		if (const auto* v = root.find("schema")) out.schema = static_cast<int>(v->as_number());
		if (out.schema != 1) { error = "unsupported recipe schema in " + path; return false; }
		if (const auto* v = root.find("title_id")) out.title_id = v->as_string();
		if (const auto* v = root.find("file")) out.file = v->as_string();
		if (out.file.empty()) { error = "recipe names no payload file: " + path; return false; }
		if (const auto* cs = root.find("checksum"))
		{
			out.checksum.enabled = true;
			if (const auto* v = cs->find("type")) out.checksum.type = v->as_string(out.checksum.type);
			if (const auto* v = cs->find("offset")) out.checksum.offset = static_cast<uint64_t>(v->as_number());
			if (const auto* v = cs->find("length")) out.checksum.length = static_cast<uint64_t>(v->as_number());
			if (const auto* v = cs->find("endian")) out.checksum.endian = v->as_string(out.checksum.endian);
			if (const auto* v = cs->find("cover")) out.checksum.cover = v->as_string(out.checksum.cover);
			if (const auto* v = cs->find("cover_offset")) out.checksum.cover_offset = static_cast<uint64_t>(v->as_number());
		}
		if (const auto* fields = root.find("fields"))
		{
			if (fields->type != json_value::kind::array) { error = "recipe fields is not an array: " + path; return false; }
			for (const auto& jf : fields->items)
			{
				recipe_field f;
				if (const auto* v = jf.find("id")) f.id = v->as_string();
				if (const auto* v = jf.find("label")) f.label = v->as_string(f.id);
				if (const auto* v = jf.find("help")) f.help = v->as_string();
				if (const auto* v = jf.find("type")) f.type = v->as_string(f.type);
				if (const auto* v = jf.find("endian")) f.endian = v->as_string(f.endian);
				if (const auto* v = jf.find("offset")) f.offset = static_cast<uint64_t>(v->as_number());
				if (const auto* v = jf.find("min")) { f.min_value = v->as_number(); f.has_min = true; }
				if (const auto* v = jf.find("max")) { f.max_value = v->as_number(); f.has_max = true; }
				if (const auto* v = jf.find("stat")) f.stat = v->as_string();
				if (const auto* v = jf.find("confidence")) f.confidence = v->as_number();
				if (f.id.empty() || recipe_field_size(f) == 0) { error = "recipe has a field with no id or a bad type: " + path; return false; }
				out.fields.push_back(std::move(f));
			}
		}
		return true;
	}

	bool find_recipe(const std::string& recipes_root, const std::string& title_id,
					 save_recipe& out, std::string& recipe_path, std::string& error)
	{
		recipe_path = (fs::path(recipes_root) / (title_id + ".json")).string();
		std::error_code ec;
		if (!fs::is_regular_file(recipe_path, ec)) return false;
		return load_recipe(recipe_path, out, error);
	}

	bool recipe_read_field(const std::vector<uint8_t>& bytes, const recipe_field& f, double& out, std::string& error)
	{
		const size_t n = recipe_field_size(f);
		if (n == 0 || f.offset + n > bytes.size()) { error = "field " + f.id + " is outside the file"; return false; }
		const uint8_t* p = bytes.data() + f.offset;
		const bool big = f.endian == "big";
		if (f.type == "f32")
		{
			const uint32_t bits = get32(p, big);
			float v;
			std::memcpy(&v, &bits, 4);
			out = v;
		}
		else if (f.type == "i32")
		{
			out = static_cast<double>(static_cast<int32_t>(get32(p, big)));
		}
		else if (n == 1) out = p[0];
		else if (n == 2) out = get16(p, big);
		else if (n == 8) out = static_cast<double>(get64(p, big));
		else out = get32(p, big);
		return true;
	}

	uint32_t recipe_checksum_value(const std::string& type, const std::vector<uint8_t>& bytes,
								   uint64_t cs_offset, uint64_t cs_length, const std::string& cover, uint64_t cover_offset)
	{
		recipe_checksum cs;
		cs.offset = cs_offset;
		cs.length = cs_length;
		cs.cover = cover;
		cs.cover_offset = cover_offset;
		std::vector<std::pair<size_t, size_t>> ranges;
		covered_ranges(cs, bytes.size(), ranges);
		std::vector<uint8_t> covered;
		for (const auto& [b, e] : ranges)
			covered.insert(covered.end(), bytes.begin() + static_cast<std::ptrdiff_t>(b), bytes.begin() + static_cast<std::ptrdiff_t>(e));
		if (type == "crc32") return crc32_of(covered.data(), covered.size());
		if (type == "crc16_ccitt") return crc16_ccitt(covered.data(), covered.size());
		if (type == "sum16") { uint32_t s = 0; for (const uint8_t b : covered) s = (s + b) & 0xFFFF; return s; }
		if (type == "sum8") { uint32_t s = 0; for (const uint8_t b : covered) s = (s + b) & 0xFF; return s; }
		if (type == "xor8") { uint32_t s = 0; for (const uint8_t b : covered) s ^= b; return s; }
		uint32_t s = 0; // sum32 fallback
		for (const uint8_t b : covered) s += b;
		return s;
	}

	bool recipe_write_checksum(std::vector<uint8_t>& bytes, const recipe_checksum& cs, std::string& error)
	{
		if (!cs.enabled) return true;
		if (cs.offset + cs.length > bytes.size() || cs.length == 0 || cs.length > 8) { error = "checksum field is outside the file"; return false; }
		const uint32_t v = recipe_checksum_value(cs.type, bytes, cs.offset, cs.length, cs.cover, cs.cover_offset);
		put_bytes(bytes.data() + cs.offset, v, static_cast<size_t>(cs.endian == "big" ? cs.length : cs.length), cs.endian == "big");
		return true;
	}

	bool recipe_checksum_ok(const std::vector<uint8_t>& bytes, const recipe_checksum& cs)
	{
		if (!cs.enabled) return true;
		if (cs.offset + cs.length > bytes.size() || cs.length == 0 || cs.length > 8) return false;
		const uint32_t expect = recipe_checksum_value(cs.type, bytes, cs.offset, cs.length, cs.cover, cs.cover_offset);
		uint64_t stored = 0;
		const uint8_t* p = bytes.data() + cs.offset;
		if (cs.endian == "big") { for (uint64_t i = 0; i < cs.length; i++) stored = (stored << 8) | p[i]; }
		else { for (uint64_t i = 0; i < cs.length; i++) stored |= static_cast<uint64_t>(p[i]) << (i * 8); }
		const uint64_t mask = cs.length >= 8 ? ~0ull : ((1ull << (cs.length * 8)) - 1);
		return (stored & mask) == (expect & mask);
	}

	bool apply_recipe(const std::string& save_path, const save_recipe& recipe,
					  const std::map<std::string, double>& values,
					  const std::string& backups_root, std::string& out_backup_path, std::string& error)
	{
		const std::string file_path = (fs::path(save_path) / recipe.file).string();
		std::vector<uint8_t> bytes;
		if (!read_file_bytes(file_path, bytes, error)) return false;
		// Validate every value before touching anything.
		for (const auto& f : recipe.fields)
		{
			const auto it = values.find(f.id);
			if (it == values.end()) continue;
			const double v = it->second;
			if (!std::isfinite(v)) { error = "field " + f.id + " is not a finite number"; return false; }
			if (f.has_min && v < f.min_value) { error = "field " + f.id + " below its minimum"; return false; }
			if (f.has_max && v > f.max_value) { error = "field " + f.id + " above its maximum"; return false; }
			if (f.type == "flag" && v != 0.0 && v != 1.0) { error = "flag field " + f.id + " must be 0 or 1"; return false; }
			if (f.offset + recipe_field_size(f) > bytes.size()) { error = "field " + f.id + " is outside the file"; return false; }
		}
		if (!backup_save(save_path, backups_root, out_backup_path, error)) return false;
		for (const auto& f : recipe.fields)
		{
			const auto it = values.find(f.id);
			if (it == values.end()) continue;
			uint8_t* p = bytes.data() + f.offset;
			const bool big = f.endian == "big";
			const size_t n = recipe_field_size(f);
			if (f.type == "f32")
			{
				const float v = static_cast<float>(it->second);
				uint32_t bits;
				std::memcpy(&bits, &v, 4);
				put_bytes(p, bits, 4, big);
			}
			else if (f.type == "i32")
			{
				put_bytes(p, static_cast<uint32_t>(static_cast<int32_t>(it->second)), 4, big);
			}
			else
			{
				put_bytes(p, static_cast<uint64_t>(it->second), n, big);
			}
		}
		if (!recipe_write_checksum(bytes, recipe.checksum, error)) return false;
		if (!write_file_atomic(file_path, bytes, error)) return false;
		// Verify what landed.
		std::vector<uint8_t> verify;
		if (!read_file_bytes(file_path, verify, error)) return false;
		if (verify.size() != bytes.size()) { error = "written file changed size"; return false; }
		for (const auto& f : recipe.fields)
		{
			const auto it = values.find(f.id);
			if (it == values.end()) continue;
			double got = 0;
			if (!recipe_read_field(verify, f, got, error)) return false;
			const double want = f.type == "f32" ? static_cast<double>(static_cast<float>(it->second)) : it->second;
			const double tol = f.type == "f32" ? 1e-6 : 0.0;
			if (std::abs(got - want) > tol) { error = "field " + f.id + " did not land as written"; return false; }
		}
		if (!recipe_checksum_ok(verify, recipe.checksum)) { error = "checksum does not verify after edit"; return false; }
		return true;
	}

	bool edit_sfo_fields(const std::string& save_path, const std::map<std::string, std::string>& changes,
						 const std::string& backups_root, std::string& out_backup_path, std::string& error)
	{
		const std::string sfo = (fs::path(save_path) / "PARAM.SFO").string();
		sfo_registry reg;
		if (!parse_sfo_file(sfo, reg, error)) return false;
		if (!backup_save(save_path, backups_root, out_backup_path, error)) return false;
		for (const auto& [k, v] : changes)
			sfo_set_string(reg, k, v);
		if (!write_file_atomic(sfo, build_sfo(reg), error)) return false;
		sfo_registry verify;
		if (!parse_sfo_file(sfo, verify, error)) return false;
		for (const auto& [k, v] : changes)
			if (sfo_string(verify, k) != v) { error = "SFO field " + k + " did not land as written"; return false; }
		return true;
	}

	int64_t find_bytes(const std::vector<uint8_t>& haystack, const std::vector<uint8_t>& needle)
	{
		if (needle.empty() || needle.size() > haystack.size()) return -1;
		const auto it = std::search(haystack.begin(), haystack.end(), needle.begin(), needle.end());
		return it == haystack.end() ? -1 : static_cast<int64_t>(it - haystack.begin());
	}

	bool patch_bytes(std::vector<uint8_t>& buffer, uint64_t offset, const std::vector<uint8_t>& data, std::string& error)
	{
		if (offset + data.size() > buffer.size()) { error = "patch runs past the end of the file"; return false; }
		std::copy(data.begin(), data.end(), buffer.begin() + static_cast<std::ptrdiff_t>(offset));
		return true;
	}
}
