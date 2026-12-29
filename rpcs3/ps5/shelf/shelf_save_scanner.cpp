// Automatic save-value finder implementation (see shelf_save_scanner.h).
// Mirrors pipeline/ps5saves/valuefind.py; keep the scoring rules in step.

#include "shelf_save_scanner.h"

#include <algorithm>
#include <cmath>
#include <cstdio>
#include <cstring>
#include <filesystem>
#include <limits>
#include <set>
#include <sstream>
#include <tuple>

namespace fs = std::filesystem;

namespace shelf
{
	const char* scan_type_name(scan_type t)
	{
		switch (t)
		{
		case scan_type::u8: return "u8";
		case scan_type::u16: return "u16";
		case scan_type::u32: return "u32";
		case scan_type::u64: return "u64";
		case scan_type::i32: return "i32";
		case scan_type::f32: return "f32";
		case scan_type::f64: return "f64";
		}
		return "u32";
	}

	size_t scan_type_size(scan_type t)
	{
		switch (t)
		{
		case scan_type::u8: return 1;
		case scan_type::u16: return 2;
		case scan_type::u32: case scan_type::i32: case scan_type::f32: return 4;
		case scan_type::u64: case scan_type::f64: return 8;
		}
		return 4;
	}

	bool parse_scan_type(const std::string& name, scan_type& out)
	{
		if (name == "u8") out = scan_type::u8;
		else if (name == "u16") out = scan_type::u16;
		else if (name == "u32") out = scan_type::u32;
		else if (name == "u64") out = scan_type::u64;
		else if (name == "i32") out = scan_type::i32;
		else if (name == "f32") out = scan_type::f32;
		else if (name == "f64") out = scan_type::f64;
		else return false;
		return true;
	}

	namespace
	{
		bool type_on(uint32_t mask, scan_type t)
		{
			switch (t)
			{
			case scan_type::u8: return mask & 1;
			case scan_type::u16: return mask & 2;
			case scan_type::u32: return mask & 4;
			case scan_type::u64: return mask & 8;
			case scan_type::i32: return mask & 16;
			case scan_type::f32: return mask & 32;
			case scan_type::f64: return mask & 64;
			}
			return false;
		}
		const scan_type kAllTypes[] = {scan_type::u8, scan_type::u16, scan_type::u32, scan_type::u64, scan_type::i32, scan_type::f32, scan_type::f64};

		bool decode_raw(const std::vector<uint8_t>& b, uint64_t off, scan_type t, bool big, double& out)
		{
			const size_t n = scan_type_size(t);
			if (off + n > b.size()) return false;
			const uint8_t* p = b.data() + off;
			auto u16 = [&]() { return big ? static_cast<uint16_t>((p[0] << 8) | p[1]) : static_cast<uint16_t>(p[0] | (p[1] << 8)); };
			auto u32 = [&]() {
				if (big) return (static_cast<uint32_t>(p[0]) << 24) | (static_cast<uint32_t>(p[1]) << 16) | (static_cast<uint32_t>(p[2]) << 8) | p[3];
				return static_cast<uint32_t>(p[0]) | (static_cast<uint32_t>(p[1]) << 8) | (static_cast<uint32_t>(p[2]) << 16) | (static_cast<uint32_t>(p[3]) << 24);
			};
			auto u64 = [&]() {
				uint64_t v = 0;
				if (big) { for (int i = 0; i < 8; i++) v = (v << 8) | p[i]; }
				else { for (int i = 0; i < 8; i++) v |= static_cast<uint64_t>(p[i]) << (i * 8); }
				return v;
			};
			switch (t)
			{
			case scan_type::u8: out = p[0]; return true;
			case scan_type::u16: out = u16(); return true;
			case scan_type::u32: out = u32(); return true;
			case scan_type::u64: out = static_cast<double>(u64()); return true;
			case scan_type::i32: out = static_cast<double>(static_cast<int32_t>(u32())); return true;
			case scan_type::f32: { const uint32_t bits = u32(); float v; std::memcpy(&v, &bits, 4); out = v; return true; }
			case scan_type::f64: { const uint64_t bits = u64(); double v; std::memcpy(&v, &bits, 8); out = v; return true; }
			}
			return false;
		}

		bool encode_raw(double value, scan_type t, bool big, std::vector<uint8_t>& out)
		{
			out.clear();
			if (!std::isfinite(value)) return false;
			const size_t n = scan_type_size(t);
			uint64_t bits = 0;
			switch (t)
			{
			case scan_type::f32: { const float v = static_cast<float>(value); uint32_t b; std::memcpy(&b, &v, 4); bits = b; break; }
			case scan_type::f64: { const double v = value; uint64_t b; std::memcpy(&b, &v, 8); bits = b; break; }
			case scan_type::i32:
			{
				if (value < static_cast<double>(std::numeric_limits<int32_t>::min()) || value > static_cast<double>(std::numeric_limits<int32_t>::max())) return false;
				bits = static_cast<uint32_t>(static_cast<int32_t>(value));
				break;
			}
			default:
			{
				if (value < 0) return false;
				const uint64_t maxv = n >= 8 ? std::numeric_limits<uint64_t>::max() : ((1ull << (n * 8)) - 1);
				if (value > static_cast<double>(maxv)) return false;
				bits = static_cast<uint64_t>(value);
				break;
			}
			}
			out.assign(n, 0);
			if (big) { for (size_t i = 0; i < n; i++) out[i] = static_cast<uint8_t>(bits >> ((n - 1 - i) * 8)); }
			else { for (size_t i = 0; i < n; i++) out[i] = static_cast<uint8_t>(bits >> (i * 8)); }
			return true;
		}

		bool is_metadata_name(const std::string& rel)
		{
			std::string base = rel.substr(rel.find_last_of('/') == std::string::npos ? 0 : rel.find_last_of('/') + 1);
			for (char& c : base) c = static_cast<char>(std::toupper(static_cast<unsigned char>(c)));
			return base == "PARAM.SFO" || base == "PARAM.PFD" || base == "ICON0.PNG" || base == "MANIFEST.JSON";
		}

		std::string lower_of(std::string s)
		{
			for (char& c : s) c = static_cast<char>(std::tolower(static_cast<unsigned char>(c)));
			return s;
		}

		// (stat, confidence) for a lone value; empty stat = implausible.
		std::pair<std::string, double> guess_stat(scan_type t, double v)
		{
			if (v == 0 || !std::isfinite(v)) return {"", 0.0};
			const bool is_float = t == scan_type::f32 || t == scan_type::f64;
			const bool integral = std::floor(v) == v;
			if (is_float)
			{
				if (v > 0 && v <= 100000 && integral) return {"health", 0.35};
				if (v >= 1e6 && v <= 1e12) return {"score", 0.30};
				if (v > 0 && v <= 100 && !integral) return {"health", 0.30};
				return {"", 0.0};
			}
			if (v >= 1 && v <= 100) return {"level", 0.30};
			if (v >= 10 && v <= 999999999 && integral && std::fmod(v, 5.0) == 0) return {"cash", 0.40};
			if (v >= 100 && v <= 999999999) return {"cash", 0.30};
			if (v >= 1 && v <= 9999) return {"ammo", 0.25};
			if (v >= 10000) return {"xp", 0.30};
			return {"", 0.0};
		}

		double exact_score(bool known, scan_type t, uint64_t off)
		{
			double s = known ? 0.97 : 0.85;
			if (off % scan_type_size(t) == 0) s += 0.05;
			if (t == scan_type::u32 || t == scan_type::f32) s += 0.02;
			return std::min(s, 0.99);
		}

		void sort_candidates(std::vector<scan_candidate>& v)
		{
			std::stable_sort(v.begin(), v.end(), [](const scan_candidate& a, const scan_candidate& b) {
				if (a.confidence != b.confidence) return a.confidence > b.confidence;
				if (a.file != b.file) return a.file < b.file;
				return a.offset < b.offset;
			});
		}

		std::string key_of(const scan_candidate& c)
		{
			return c.file + "|" + std::to_string(c.offset) + "|" + scan_type_name(c.type) + "|" + c.endian;
		}

		std::string json_escape(const std::string& s)
		{
			std::string out;
			for (const char c : s)
			{
				switch (c)
				{
				case '"': out += "\\\""; break;
				case '\\': out += "\\\\"; break;
				case '\n': out += "\\n"; break;
				case '\r': out += "\\r"; break;
				case '\t': out += "\\t"; break;
				default:
					if (static_cast<unsigned char>(c) < 0x20) { char buf[8]; std::snprintf(buf, sizeof(buf), "\\u%04x", c); out += buf; }
					else out += c;
				}
			}
			return out;
		}
	}

	save_files_map payload_only(const save_files_map& files, bool include_metadata)
	{
		if (include_metadata) return files;
		save_files_map out;
		for (const auto& [rel, data] : files)
			if (!is_metadata_name(rel))
				out.emplace(rel, data);
		return out;
	}

	bool capture_snapshot(const std::string& save_path, save_files_map& out, std::string& error)
	{
		out.clear();
		std::error_code ec;
		const fs::path root = fs::path(save_path);
		if (!fs::is_directory(root, ec)) { error = "save folder is not there: " + save_path; return false; }
		for (const auto& e : fs::recursive_directory_iterator(root, ec))
		{
			if (ec || !e.is_regular_file(ec)) continue;
			const std::string rel = fs::relative(e.path(), root, ec).generic_string();
			if (ec || is_metadata_name(rel)) continue;
			std::vector<uint8_t> bytes;
			if (!read_file_bytes(e.path().string(), bytes, error)) return false;
			out.emplace(rel, std::move(bytes));
		}
		return true;
	}

	std::vector<scan_candidate> scan_exact(const save_files_map& files, double value, const scan_options& opts,
										   const std::string& known_stat)
	{
		std::vector<scan_candidate> out;
		const bool integral = std::floor(value) == value && std::isfinite(value);
		for (const auto& [rel, data] : payload_only(files, opts.include_metadata_files))
		{
			for (const scan_type t : kAllTypes)
			{
				if (!type_on(opts.types, t)) continue;
				const size_t n = scan_type_size(t);
				const bool is_float = t == scan_type::f32 || t == scan_type::f64;
				const double want_value = (integral && !is_float) ? std::floor(value) : value;
				for (const bool big : {false, true})
				{
					if (big && (!opts.both_endian || n == 1)) continue;
					std::vector<uint8_t> pat;
					if (!encode_raw(want_value, t, big, pat)) continue;
					// For floats the pattern IS the value's bits; integers matched exactly.
					for (size_t start = 0; start + n <= data.size();)
					{
						const auto it = std::search(data.begin() + static_cast<std::ptrdiff_t>(start), data.end(), pat.begin(), pat.end());
						if (it == data.end()) break;
						const size_t off = static_cast<size_t>(it - data.begin());
						double got = value;
						decode_raw(data, off, t, big, got);
						scan_candidate c;
						c.file = rel;
						c.offset = off;
						c.type = t;
						c.endian = big ? "big" : "little";
						c.value = got;
						auto [stat, conf] = guess_stat(t, got);
						c.stat = known_stat.empty() ? stat : known_stat;
						c.confidence = exact_score(!known_stat.empty(), t, off);
						c.note = "exact value match";
						out.push_back(std::move(c));
						start = off + 1;
					}
				}
			}
		}
		sort_candidates(out);
		if (out.size() > opts.max_results) out.resize(opts.max_results);
		return out;
	}

	std::vector<scan_candidate> scan_diff(const save_files_map& old_files, const save_files_map& new_files,
										  const scan_options& opts)
	{
		std::vector<scan_candidate> out;
		const auto old_p = payload_only(old_files, opts.include_metadata_files);
		const auto new_p = payload_only(new_files, opts.include_metadata_files);
		for (const auto& [rel, new_data] : new_p)
		{
			const auto oit = old_p.find(rel);
			if (oit == old_p.end() || oit->second.size() != new_data.size()) continue;
			const auto& old_data = oit->second;
			std::vector<size_t> changed;
			for (size_t i = 0; i < new_data.size(); i++)
				if (old_data[i] != new_data[i]) changed.push_back(i);
			if (changed.empty()) continue;
			std::set<std::tuple<uint64_t, scan_type, bool>> seen;
			for (const scan_type t : kAllTypes)
			{
				if (!type_on(opts.types, t)) continue;
				const size_t n = scan_type_size(t);
				for (const bool big : {false, true})
				{
					if (big && (!opts.both_endian || n == 1)) continue;
					for (const size_t i : changed)
					{
						const std::set<uint64_t> bases = {n > 1 ? static_cast<uint64_t>(i - (i % n)) : static_cast<uint64_t>(i),
														  static_cast<uint64_t>(i)};
						for (const uint64_t base : bases)
						{
							if (!seen.emplace(base, t, big).second) continue;
							double ov = 0, nv = 0;
							if (!decode_raw(old_data, base, t, big, ov) || !decode_raw(new_data, base, t, big, nv)) continue;
							if (ov == nv || !std::isfinite(nv)) continue;
							auto [stat, conf] = guess_stat(t, nv);
							conf = std::max(conf, (base % n == 0) ? 0.55 : 0.40);
							scan_candidate c;
							c.file = rel;
							c.offset = base;
							c.type = t;
							c.endian = big ? "big" : "little";
							c.value = nv;
							c.previous = ov;
							c.has_previous = true;
							c.stat = stat;
							c.confidence = std::min(conf, 0.95);
							std::ostringstream note;
							note << "changed " << ov << " -> " << nv;
							c.note = note.str();
							out.push_back(std::move(c));
						}
					}
				}
			}
		}
		sort_candidates(out);
		if (out.size() > opts.max_results) out.resize(opts.max_results);
		return out;
	}

	std::vector<scan_candidate> scan_stats(const save_files_map& files,
										   const std::map<std::string, double>& known_in, const scan_options& opts)
	{
		std::map<std::string, double> known;
		for (const auto& [k, v] : known_in) known[lower_of(k)] = v;
		const auto payload = payload_only(files, opts.include_metadata_files);
		const scan_type stats_types[] = {scan_type::u16, scan_type::u32, scan_type::i32, scan_type::f32};
		std::map<std::string, size_t> index_of;
		std::vector<scan_candidate> out;
		for (const auto& [rel, data] : payload)
		{
			if (data.size() > 64ull * 1024 * 1024) continue;
			for (const scan_type t : stats_types)
			{
				if (!type_on(opts.types, t)) continue;
				const size_t n = scan_type_size(t);
				for (const bool big : {false, true})
				{
					if (big && !opts.both_endian) continue;
					for (size_t off = 0; off + n <= data.size(); off += n)
					{
						double v = 0;
						if (!decode_raw(data, off, t, big, v) || v == 0 || !std::isfinite(v)) continue;
						auto [stat, conf] = guess_stat(t, v);
						for (const auto& [kstat, kval] : known)
						{
							if (v == kval) { stat = kstat; conf = 0.98; break; }
						}
						if (conf <= 0) continue;
						scan_candidate c;
						c.file = rel;
						c.offset = off;
						c.type = t;
						c.endian = big ? "big" : "little";
						c.value = v;
						c.stat = stat;
						c.confidence = conf;
						c.note = "heuristic";
						index_of[key_of(c)] = out.size();
						out.push_back(std::move(c));
					}
				}
			}
		}
		// Pair pass: (current, max) side by side is the loudest signal.
		const std::vector<scan_candidate> base = out;
		for (const scan_candidate& cand : base)
		{
			if (cand.stat == "xp" || cand.stat == "score" || cand.stat == "level" || cand.stat == "cash") continue;
			const auto it = payload.find(cand.file);
			if (it == payload.end()) continue;
			double mx = 0;
			const uint64_t noff = cand.offset + scan_type_size(cand.type);
			if (!decode_raw(it->second, noff, cand.type, cand.endian == "big", mx)) continue;
			if (!(cand.value > 0 && cand.value <= mx && mx <= 1000000 && std::floor(mx) == mx)) continue;
			scan_candidate& slot = out[index_of[key_of(cand)]];
			if (slot.stat != "stamina") slot.stat = "health";
			slot.confidence = std::max(slot.confidence, 0.8);
			std::ostringstream note;
			note << "pair current/max " << cand.value << "/" << mx << " next door";
			slot.note = note.str();
			scan_candidate top;
			top.file = cand.file;
			top.offset = noff;
			top.type = cand.type;
			top.endian = cand.endian;
			top.value = mx;
			top.stat = "max_health";
			top.confidence = 0.8;
			top.note = "pair max for the value before it";
			const auto existing = index_of.find(key_of(top));
			if (existing == index_of.end())
			{
				index_of[key_of(top)] = out.size();
				out.push_back(std::move(top));
			}
			else
			{
				// The max slot usually already guessed as its own "health";
				// the pair evidence relabels it.
				scan_candidate& mslot = out[existing->second];
				mslot.stat = "max_health";
				mslot.confidence = std::max(mslot.confidence, 0.8);
				mslot.note = top.note;
			}
		}
		sort_candidates(out);
		if (out.size() > opts.max_results) out.resize(opts.max_results);
		return out;
	}

	std::vector<scan_candidate> scan_between(const save_files_map& files, double low, double high,
											 const scan_options& opts, const std::string& known_stat)
	{
		std::vector<scan_candidate> out;
		for (const auto& [rel, data] : payload_only(files, opts.include_metadata_files))
		{
			for (const scan_type t : {scan_type::f32, scan_type::f64})
			{
				if (!type_on(opts.types, t)) continue;
				const size_t n = scan_type_size(t);
				for (const bool big : {false, true})
				{
					if (big && !opts.both_endian) continue;
					for (size_t off = 0; off + n <= data.size(); off++)
					{
						double v = 0;
						if (!decode_raw(data, off, t, big, v) || !std::isfinite(v) || v < low || v > high) continue;
						auto [stat, conf] = guess_stat(t, v);
						(void)conf;
						scan_candidate c;
						c.file = rel;
						c.offset = off;
						c.type = t;
						c.endian = big ? "big" : "little";
						c.value = v;
						c.stat = known_stat.empty() ? stat : known_stat;
						c.confidence = (off % n == 0) ? 0.9 : 0.75;
						c.note = "in displayed range";
						out.push_back(std::move(c));
					}
				}
			}
		}
		sort_candidates(out);
		if (out.size() > opts.max_results) out.resize(opts.max_results);
		return out;
	}

	std::vector<scan_candidate> scan_diff_multi(const std::vector<save_files_map>& snapshots,
												const std::vector<double>& expected_deltas,
												const std::vector<std::pair<size_t, size_t>>& stable_pairs,
												const scan_options& opts)
	{
		std::vector<scan_candidate> out;
		if (snapshots.size() < 2) return out;
		std::vector<save_files_map> snaps;
		snaps.reserve(snapshots.size());
		for (const auto& s : snapshots) snaps.push_back(payload_only(s, opts.include_metadata_files));
		for (const auto& [rel, first] : snaps[0])
		{
			bool common = true;
			for (const auto& s : snaps) if (s.find(rel) == s.end()) common = false;
			if (!common) continue;
			std::vector<const std::vector<uint8_t>*> per;
			for (const auto& s : snaps) per.push_back(&s.at(rel));
			const size_t size = per[0]->size();
			bool same_size = true;
			for (const auto* b : per) if (b->size() != size) same_size = false;
			if (!same_size || size == 0) continue;
			std::vector<double> flip_frac;
			for (size_t i = 1; i < per.size(); i++)
			{
				size_t diff = 0;
				for (size_t j = 0; j < size; j++) if ((*per[i - 1])[j] != (*per[i])[j]) diff++;
				flip_frac.push_back(static_cast<double>(diff) / static_cast<double>(size));
			}
			const double max_flip = *std::max_element(flip_frac.begin(), flip_frac.end());
			for (const scan_type t : kAllTypes)
			{
				if (!type_on(opts.types, t)) continue;
				const size_t n = scan_type_size(t);
				for (const bool big : {false, true})
				{
					if (big && (!opts.both_endian || n == 1)) continue;
					for (size_t off = 0; off + n <= size; off++)
					{
						std::vector<double> vals;
						vals.reserve(per.size());
						bool decode_ok = true;
						for (const auto* b : per)
						{
							double v = 0;
							if (!decode_raw(*b, off, t, big, v) || !std::isfinite(v)) { decode_ok = false; break; }
							vals.push_back(v);
						}
						if (!decode_ok) continue;
						bool ok = true;
						bool any_known = false, all_matched = true;
						std::ostringstream seq;
						for (size_t i = 1; i < vals.size() && ok; i++)
						{
							if (vals[i] == vals[i - 1]) { ok = false; break; }
							seq << vals[i - 1] << "->" << vals[i] << (i + 1 < vals.size() ? ", " : "");
							const double exp = (i - 1 < expected_deltas.size()) ? expected_deltas[i - 1] : std::numeric_limits<double>::quiet_NaN();
							if (!std::isnan(exp))
							{
								any_known = true;
								const double d = vals[i] - vals[i - 1];
								const double tol = (t == scan_type::f32 || t == scan_type::f64) ? 1e-4 * std::max(1.0, std::abs(exp)) : 0.0;
								if (std::abs(d - exp) > tol) { ok = false; all_matched = false; }
							}
						}
						if (!ok) continue;
						for (const auto& [a, b] : stable_pairs)
						{
							if (a >= vals.size() || b >= vals.size() || vals[a] != vals[b]) { ok = false; break; }
						}
						if (!ok) continue;
						auto [stat, conf] = guess_stat(t, vals.back());
						conf = std::max(conf, 0.8 + 0.03 * static_cast<double>(vals.size() - 2));
						if (any_known && all_matched) conf = 0.97;
						std::string note = "changed every step: " + seq.str();
						if (!stable_pairs.empty()) note += "; stable in untouched pair(s)";
						if (max_flip > 0.5) { conf = std::min(conf, 0.6); note += "; WARNING most of the file changed (encrypted/compressed?)"; }
						scan_candidate c;
						c.file = rel;
						c.offset = off;
						c.type = t;
						c.endian = big ? "big" : "little";
						c.value = vals.back();
						c.previous = vals.front();
						c.has_previous = true;
						c.stat = stat;
						c.confidence = std::min(conf, 0.97);
						c.note = std::move(note);
						out.push_back(std::move(c));
					}
				}
			}
		}
		sort_candidates(out);
		if (out.size() > opts.max_results) out.resize(opts.max_results);
		return out;
	}

	std::vector<discovered_checksum> discover_checksums(const std::vector<save_files_map>& snapshots)
	{
		std::vector<discovered_checksum> out;
		if (snapshots.size() < 2) return out;
		std::vector<save_files_map> snaps;
		for (const auto& s : snapshots) snaps.push_back(payload_only(s, false));
		const std::pair<const char*, uint64_t> types[] = {{"crc32", 4}, {"crc16_ccitt", 2}, {"sum32", 4}, {"sum16", 2}, {"sum8", 1}, {"xor8", 1}};
		auto covered_differs = [&](const std::vector<const std::vector<uint8_t>*>& per, uint64_t off, uint64_t len) {
			for (size_t k = 1; k < per.size(); k++)
			{
				const auto& a = *per[0];
				const auto& b = *per[k];
				const size_t ac = a.size() >= len ? a.size() - static_cast<size_t>(len) : 0;
				const size_t bc = b.size() >= len ? b.size() - static_cast<size_t>(len) : 0;
				if (ac != bc) return true;
				if (std::memcmp(a.data(), b.data(), static_cast<size_t>(std::min<uint64_t>(off, a.size()))) != 0) return true;
				const size_t a_tail = static_cast<size_t>(off + len);
				if (a_tail < a.size() && std::memcmp(a.data() + a_tail, b.data() + a_tail, a.size() - a_tail) != 0) return true;
			}
			return false;
		};
		for (const auto& [rel, first] : snaps[0])
		{
			bool common = true;
			for (const auto& s : snaps) if (s.find(rel) == s.end()) common = false;
			if (!common) continue;
			std::vector<const std::vector<uint8_t>*> per;
			for (const auto& s : snaps) per.push_back(&s.at(rel));
			bool too_big = false;
			for (const auto* b : per) if (b->size() > 4ull * 1024 * 1024 || b->size() < 8) too_big = true;
			if (too_big) continue;
			// Sum/xor totals per snapshot: each offset test is O(1).
			std::vector<uint64_t> sums, xors;
			for (const auto* b : per)
			{
				uint64_t ssum = 0;
				uint8_t xx = 0;
				for (const uint8_t by : *b) { ssum += by; xx ^= by; }
				sums.push_back(ssum);
				xors.push_back(xx);
			}
			for (const auto& [tname, len] : types)
			{
				const std::string type = tname;
				const bool is_crc = type.rfind("crc", 0) == 0;
				if (type == "crc16_ccitt" && per[0]->size() > 512 * 1024) continue;
				std::vector<uint64_t> cand_offs;
				if (is_crc)
				{
					std::set<uint64_t> set_offs;
					const size_t n0 = per[0]->size();
					for (uint64_t o = 0; o + len <= std::min<size_t>(n0, 1024); o += len) set_offs.insert(o);
					for (uint64_t o = n0 > 1024 ? n0 - 1024 : 0; o + len <= n0; o += len) set_offs.insert(o);
					set_offs.insert(0);
					cand_offs.assign(set_offs.begin(), set_offs.end());
				}
				else
				{
					for (uint64_t o = 0; o + len <= per[0]->size(); o++) cand_offs.push_back(o);
				}
				for (const bool big : {false, true})
				{
					if (big && len == 1) continue;
					for (const uint64_t off : cand_offs)
					{
						bool ok = true;
						for (size_t k = 0; k < per.size() && ok; k++)
						{
							const auto& b = *per[k];
							if (off + len > b.size()) { ok = false; break; }
							uint64_t want = 0;
							if (is_crc)
							{
								recipe_checksum cs;
								cs.enabled = true;
								cs.type = type;
								cs.offset = off;
								cs.length = len;
								cs.endian = big ? "big" : "little";
								cs.cover = "except_self";
								want = recipe_checksum_value(type, b, off, len, "except_self", 0);
							}
							else if (type == "xor8")
							{
								want = xors[k];
								for (uint64_t i = 0; i < len; i++) want ^= b[static_cast<size_t>(off + i)];
							}
							else
							{
								const uint64_t mask = len >= 8 ? ~0ull : ((1ull << (len * 8)) - 1);
								uint64_t stored_sum = 0;
								for (uint64_t i = 0; i < len; i++) stored_sum += b[static_cast<size_t>(off + i)];
								want = (sums[k] - stored_sum) & mask;
							}
							uint64_t stored = 0;
							if (big) { for (uint64_t i = 0; i < len; i++) stored = (stored << 8) | b[static_cast<size_t>(off + i)]; }
							else { for (uint64_t i = 0; i < len; i++) stored |= static_cast<uint64_t>(b[static_cast<size_t>(off + i)]) << (i * 8); }
							if (stored != want) ok = false;
						}
						if (ok && covered_differs(per, off, len))
						{
							discovered_checksum d;
							d.file = rel;
							d.type = type;
							d.offset = off;
							d.length = len;
							d.endian = big ? "big" : "little";
							d.confidence = 1.0;
							d.evidence = static_cast<int>(per.size());
							d.note = type + " over rest of file matches in all " + std::to_string(per.size()) + " snapshots";
							out.push_back(std::move(d));
						}
					}
				}
			}
		}
		std::stable_sort(out.begin(), out.end(), [](const discovered_checksum& a, const discovered_checksum& b) {
			if (a.file != b.file) return a.file < b.file;
			if (a.offset != b.offset) return a.offset < b.offset;
			return a.type < b.type;
		});
		return out;
	}

	std::vector<scan_candidate> pick_top_per_stat(const std::vector<scan_candidate>& candidates)
	{
		std::map<std::string, scan_candidate> best;
		for (const auto& c : candidates)
		{
			if (c.stat.empty()) continue;
			const auto it = best.find(c.stat);
			if (it == best.end() || c.confidence > it->second.confidence)
				best[c.stat] = c;
		}
		std::vector<scan_candidate> out;
		for (const auto& [stat, c] : best) out.push_back(c);
		return out;
	}

	bool decode_candidate(const std::vector<uint8_t>& bytes, const scan_candidate& c, double& out, std::string& error)
	{
		if (!decode_raw(bytes, c.offset, c.type, c.endian == "big", out))
		{
			error = "candidate is outside the file";
			return false;
		}
		return true;
	}

	bool encode_candidate(std::vector<uint8_t>& bytes, const scan_candidate& c, double value, std::string& error)
	{
		std::vector<uint8_t> enc;
		if (!encode_raw(value, c.type, c.endian == "big", enc))
		{
			error = "value does not fit a " + std::string(scan_type_name(c.type));
			return false;
		}
		if (c.offset + enc.size() > bytes.size())
		{
			error = "candidate is outside the file";
			return false;
		}
		std::copy(enc.begin(), enc.end(), bytes.begin() + static_cast<std::ptrdiff_t>(c.offset));
		return true;
	}

	bool apply_candidate_edit(const std::string& save_path, const scan_candidate& c, double new_value,
							  const std::string& backups_root, std::string& out_backup_path, std::string& error)
	{
		if (is_metadata_name(c.file)) { error = "refusing to edit a metadata file"; return false; }
		const std::string file_path = (fs::path(save_path) / c.file).string();
		std::vector<uint8_t> bytes;
		if (!read_file_bytes(file_path, bytes, error)) return false;
		if (!encode_candidate(bytes, c, new_value, error)) return false;
		if (!backup_save(save_path, backups_root, out_backup_path, error)) return false;
		if (!write_file_atomic(file_path, bytes, error)) return false;
		std::vector<uint8_t> verify;
		if (!read_file_bytes(file_path, verify, error)) return false;
		double got = 0;
		if (!decode_candidate(verify, c, got, error)) return false;
		const double tol = (c.type == scan_type::f32) ? 1e-4 : 0.0;
		if (std::abs(got - new_value) > tol) { error = "value did not land as written"; return false; }
		return true;
	}

	std::vector<save_recipe> candidates_to_recipes(const std::vector<scan_candidate>& confirmed,
												   const std::string& title_id,
												   const std::map<std::string, recipe_checksum>& checksums_by_file)
	{
		std::map<std::string, std::vector<scan_candidate>> by_file;
		std::set<std::tuple<std::string, uint64_t, scan_type, std::string>> seen;
		for (const auto& c : confirmed)
		{
			if (!seen.emplace(c.file, c.offset, c.type, c.endian).second) continue;
			by_file[c.file].push_back(c);
		}
		std::vector<save_recipe> out;
		for (auto& [file, cs] : by_file)
		{
			std::stable_sort(cs.begin(), cs.end(), [](const scan_candidate& a, const scan_candidate& b) { return a.offset < b.offset; });
			save_recipe r;
			r.schema = 1;
			r.title_id = title_id;
			r.file = file;
			if (const auto cit = checksums_by_file.find(file); cit != checksums_by_file.end())
				r.checksum = cit->second;
			std::map<std::string, int> used;
			for (const auto& c : cs)
			{
				recipe_field f;
				std::string base = c.stat.empty() ? "value" : c.stat;
				const int n = used[base]++;
				f.id = n == 0 ? base : base + "_" + std::to_string(n + 1);
				f.label = stat_label(c.stat.empty() ? "value" : c.stat);
				f.help = c.note;
				f.type = scan_type_name(c.type);
				f.endian = c.endian;
				f.offset = c.offset;
				f.stat = c.stat;
				f.confidence = c.confidence;
				r.fields.push_back(std::move(f));
			}
			out.push_back(std::move(r));
		}
		return out;
	}

	std::string recipe_to_json(const save_recipe& recipe)
	{
		std::ostringstream ss;
		ss << "{\n  \"schema\": " << recipe.schema
		   << ",\n  \"title_id\": \"" << json_escape(recipe.title_id) << "\""
		   << ",\n  \"file\": \"" << json_escape(recipe.file) << "\"";
		if (recipe.checksum.enabled)
		{
			ss << ",\n  \"checksum\": {\"type\": \"" << json_escape(recipe.checksum.type)
			   << "\", \"offset\": " << recipe.checksum.offset
			   << ", \"length\": " << recipe.checksum.length
			   << ", \"endian\": \"" << json_escape(recipe.checksum.endian)
			   << "\", \"cover\": \"" << json_escape(recipe.checksum.cover) << "\"}";
		}
		ss << ",\n  \"fields\": [";
		for (size_t i = 0; i < recipe.fields.size(); i++)
		{
			const auto& f = recipe.fields[i];
			if (i) ss << ",";
			ss << "\n    {\"id\": \"" << json_escape(f.id) << "\", \"label\": \"" << json_escape(f.label) << "\""
			   << ", \"offset\": " << f.offset << ", \"type\": \"" << json_escape(f.type)
			   << "\", \"endian\": \"" << json_escape(f.endian) << "\"";
			if (!f.stat.empty()) ss << ", \"stat\": \"" << json_escape(f.stat) << "\"";
			if (f.confidence > 0) { ss << ", \"confidence\": "; ss.setf(std::ios::fixed); ss.precision(3); ss << f.confidence; ss.unsetf(std::ios::floatfield); }
			if (f.has_min) ss << ", \"min\": " << f.min_value;
			if (f.has_max) ss << ", \"max\": " << f.max_value;
			if (!f.help.empty()) ss << ", \"help\": \"" << json_escape(f.help) << "\"";
			ss << "}";
		}
		ss << "\n  ]\n}\n";
		return ss.str();
	}

	bool save_recipe_file(const std::string& path, const save_recipe& recipe, std::string& error)
	{
		const std::string text = recipe_to_json(recipe);
		return write_file_atomic(path, std::vector<uint8_t>(text.begin(), text.end()), error);
	}

	std::string stat_label(const std::string& stat)
	{
		if (stat == "cash") return "Cash";
		if (stat == "health") return "Health";
		if (stat == "max_health") return "Max health";
		if (stat == "stamina") return "Stamina";
		if (stat == "mana") return "Mana";
		if (stat == "level") return "Level";
		if (stat == "xp") return "XP";
		if (stat == "score") return "Score";
		if (stat == "ammo") return "Ammo";
		return "Value";
	}
}
