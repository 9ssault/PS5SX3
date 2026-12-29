// Minimal JSON reader (see shelf_json.h). No writes: the pipeline owns
// writing JSON, the shelf only reads it.

#include "shelf_json.h"

#include <cctype>
#include <cmath>
#include <cstdlib>
#include <fstream>
#include <sstream>

namespace shelf
{
	const json_value* json_value::find(const std::string& key) const
	{
		if (type != kind::object)
			return nullptr;
		for (const auto& [k, v] : members)
			if (k == key)
				return &v;
		return nullptr;
	}

	std::string json_value::as_string(const std::string& fallback) const
	{
		return type == kind::string ? text : fallback;
	}

	double json_value::as_number(double fallback) const
	{
		return type == kind::number ? number : fallback;
	}

	namespace
	{
		struct parser
		{
			const std::string& s;
			size_t pos = 0;
			std::string& error;

			void ws() { while (pos < s.size() && std::isspace(static_cast<unsigned char>(s[pos]))) pos++; }
			bool fail(const char* what)
			{
				error = std::string(what) + " at byte " + std::to_string(pos);
				return false;
			}
			char peek() { return pos < s.size() ? s[pos] : '\0'; }

			bool literal(const char* word)
			{
				const size_t n = std::char_traits<char>::length(word);
				if (s.compare(pos, n, word) == 0) { pos += n; return true; }
				return fail("bad literal");
			}

			bool hex4(unsigned& cp)
			{
				if (pos + 4 > s.size()) return fail("short \\u escape");
				cp = 0;
				for (int i = 0; i < 4; i++)
				{
					const char c = s[pos++];
					cp <<= 4;
					if (c >= '0' && c <= '9') cp += static_cast<unsigned>(c - '0');
					else if (c >= 'a' && c <= 'f') cp += static_cast<unsigned>(c - 'a' + 10);
					else if (c >= 'A' && c <= 'F') cp += static_cast<unsigned>(c - 'A' + 10);
					else return fail("bad \\u escape");
				}
				return true;
			}

			static void utf8(std::string& out, unsigned cp)
			{
				if (cp < 0x80) out += static_cast<char>(cp);
				else if (cp < 0x800) { out += static_cast<char>(0xC0 | (cp >> 6)); out += static_cast<char>(0x80 | (cp & 0x3F)); }
				else if (cp < 0x10000) { out += static_cast<char>(0xE0 | (cp >> 12)); out += static_cast<char>(0x80 | ((cp >> 6) & 0x3F)); out += static_cast<char>(0x80 | (cp & 0x3F)); }
				else { out += static_cast<char>(0xF0 | (cp >> 18)); out += static_cast<char>(0x80 | ((cp >> 12) & 0x3F)); out += static_cast<char>(0x80 | ((cp >> 6) & 0x3F)); out += static_cast<char>(0x80 | (cp & 0x3F)); }
			}

			bool string_value(std::string& out)
			{
				if (peek() != '"') return fail("expected string");
				pos++;
				while (pos < s.size())
				{
					const char c = s[pos++];
					if (c == '"') return true;
					if (c != '\\') { out += c; continue; }
					if (pos >= s.size()) break;
					const char e = s[pos++];
					switch (e)
					{
					case '"': out += '"'; break;
					case '\\': out += '\\'; break;
					case '/': out += '/'; break;
					case 'b': out += '\b'; break;
					case 'f': out += '\f'; break;
					case 'n': out += '\n'; break;
					case 'r': out += '\r'; break;
					case 't': out += '\t'; break;
					case 'u':
					{
						unsigned cp = 0;
						if (!hex4(cp)) return false;
						if (cp >= 0xD800 && cp <= 0xDBFF && pos + 1 < s.size() && s[pos] == '\\' && s[pos + 1] == 'u')
						{
							pos += 2;
							unsigned lo = 0;
							if (!hex4(lo)) return false;
							if (lo >= 0xDC00 && lo <= 0xDFFF)
								cp = 0x10000 + ((cp - 0xD800) << 10) + (lo - 0xDC00);
						}
						utf8(out, cp);
						break;
					}
					default: return fail("bad escape");
					}
				}
				return fail("unterminated string");
			}

			bool value(json_value& out)
			{
				ws();
				const char c = peek();
				if (c == '{')
				{
					pos++;
					out.type = json_value::kind::object;
					ws();
					if (peek() == '}') { pos++; return true; }
					while (true)
					{
						ws();
						std::string key;
						if (!string_value(key)) return false;
						ws();
						if (peek() != ':') return fail("expected ':'");
						pos++;
						json_value v;
						if (!value(v)) return false;
						out.members.emplace_back(std::move(key), std::move(v));
						ws();
						if (peek() == ',') { pos++; continue; }
						if (peek() == '}') { pos++; return true; }
						return fail("expected ',' or '}'");
					}
				}
				if (c == '[')
				{
					pos++;
					out.type = json_value::kind::array;
					ws();
					if (peek() == ']') { pos++; return true; }
					while (true)
					{
						json_value v;
						if (!value(v)) return false;
						out.items.push_back(std::move(v));
						ws();
						if (peek() == ',') { pos++; continue; }
						if (peek() == ']') { pos++; return true; }
						return fail("expected ',' or ']'");
					}
				}
				if (c == '"')
				{
					out.type = json_value::kind::string;
					return string_value(out.text);
				}
				if (s.compare(pos, 4, "true") == 0) { pos += 4; out.type = json_value::kind::boolean; out.boolean = true; return true; }
				if (s.compare(pos, 5, "false") == 0) { pos += 5; out.type = json_value::kind::boolean; out.boolean = false; return true; }
				if (s.compare(pos, 4, "null") == 0) { pos += 4; out.type = json_value::kind::null; return true; }
				if (c == '-' || (c >= '0' && c <= '9'))
				{
					const size_t start = pos;
					if (peek() == '-') pos++;
					while (pos < s.size() && (std::isdigit(static_cast<unsigned char>(s[pos])) || s[pos] == '.' || s[pos] == 'e' || s[pos] == 'E' || s[pos] == '+' || s[pos] == '-')) pos++;
					const std::string num = s.substr(start, pos - start);
					char* endp = nullptr;
					out.number = std::strtod(num.c_str(), &endp);
					if (!endp || *endp != '\0') return fail("bad number");
					out.type = json_value::kind::number;
					return true;
				}
				return fail("unexpected character");
			}
		};
	}

	bool parse_json(const std::string& text, json_value& out, std::string& error)
	{
		parser p{text, 0, error};
		if (!p.value(out))
			return false;
		p.ws();
		if (p.pos != text.size())
		{
			error = "trailing data at byte " + std::to_string(p.pos);
			return false;
		}
		return true;
	}

	bool parse_json_file(const std::string& path, json_value& out, std::string& error)
	{
		std::ifstream in(path, std::ios::binary);
		if (!in) { error = "cannot open " + path; return false; }
		std::ostringstream ss;
		ss << in.rdbuf();
		return parse_json(ss.str(), out, error);
	}
}
