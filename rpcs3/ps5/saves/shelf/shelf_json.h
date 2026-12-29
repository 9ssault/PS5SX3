// RPCS3-PS5 launcher ("the shelf"): a minimal JSON reader for the saves
// feature (catalog manifests and editor recipes). Dependency-free on
// purpose: the shelf links no JSON library today, and these files are
// small, flat, and machine-written by the catalog pipeline.
//
// Copyright (C) 2026 swordpdf
// SPDX-License-Identifier: GPL-2.0-only

#pragma once

#include <cstdint>
#include <string>
#include <utility>
#include <vector>

namespace shelf
{
	struct json_value
	{
		enum class kind
		{
			null,
			boolean,
			number,
			string,
			array,
			object,
		};

		kind type = kind::null;
		bool boolean = false;
		double number = 0;
		std::string text;
		std::vector<json_value> items;                          // array
		std::vector<std::pair<std::string, json_value>> members; // object, in file order

		const json_value* find(const std::string& key) const;   // object member or nullptr
		std::string as_string(const std::string& fallback = "") const;
		double as_number(double fallback = 0) const;
		bool is_object() const { return type == kind::object; }
	};

	// Parses one JSON document. error names the byte offset of the failure.
	bool parse_json(const std::string& text, json_value& out, std::string& error);
	bool parse_json_file(const std::string& path, json_value& out, std::string& error);
}
