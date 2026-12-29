// RPCS3-PS5 launcher ("the shelf"): PS3-XMB theme tokens for the saves
// pages. Values only — the pages draw with shelf_paint.h's painter
// (gradient/hgradient/fill/shadow/text_mid) using these constants, so
// the catalog face matches the PS3 XMB wave aesthetic inside the
// shelf's own 1080dp stage. See docs/UI-PS3-THEME.md for the layouts
// these numbers were picked for.
//
// Copyright (C) 2026 swordpdf
// SPDX-License-Identifier: GPL-2.0-only

#pragma once

#include <cstdint>

namespace shelf::saves_theme
{
	struct rgb
	{
		uint8_t r, g, b;
	};

	// XMB deep-water blues (PS3 system theme family).
	inline constexpr rgb kBackgroundTop{0x07, 0x18, 0x38};
	inline constexpr rgb kBackgroundMid{0x0B, 0x2A, 0x55};
	inline constexpr rgb kBackgroundLow{0x12, 0x3D, 0x74};
	inline constexpr rgb kWaveNear{0x1D, 0x5C, 0x9E};
	inline constexpr rgb kWaveFar{0x0E, 0x33, 0x63};
	inline constexpr rgb kAccent{0x57, 0xC7, 0xFF};      // XMB selection cyan
	inline constexpr rgb kAccentDim{0x2E, 0x7F, 0xB8};
	inline constexpr rgb kCard{0x10, 0x26, 0x47};        // translucent dark card base
	inline constexpr rgb kCardEdge{0x3D, 0x6E, 0xA8};
	inline constexpr rgb kTextPrimary{0xF2, 0xF7, 0xFF};
	inline constexpr rgb kTextSecondary{0xA9, 0xC3, 0xDE};
	inline constexpr rgb kTextMuted{0x6E, 0x89, 0xA6};
	inline constexpr rgb kVerified{0x5E, 0xE8, 0x8A};    // smoke/community tier
	inline constexpr rgb kProvisional{0xFF, 0xC9, 0x57}; // static-only tier
	inline constexpr rgb kBlocked{0xFF, 0x7A, 0x6B};     // needs_decrypt / broken

	// Layout (dp on the shelf's 1080dp stage).
	inline constexpr float kRowHeight = 92.0f;
	inline constexpr float kRowGap = 10.0f;
	inline constexpr float kCardRadius = 18.0f;
	inline constexpr float kIconSize = 64.0f;
	inline constexpr float kTitlePx = 30.0f;
	inline constexpr float kMetaPx = 21.0f;
	inline constexpr float kBadgePx = 17.0f;
	inline constexpr float kPageMargin = 64.0f;
	inline constexpr float kWaveBand = 210.0f; // height of the drawn wave strip at the screen foot

	// Quality tier -> badge colour, mirroring the catalog's ranking.
	inline constexpr rgb tier_colour(int tier) // 0 smoke, 1 community, 2 static, 3 unverified
	{
		return tier <= 1 ? kVerified : tier == 2 ? kProvisional : kBlocked;
	}
}
