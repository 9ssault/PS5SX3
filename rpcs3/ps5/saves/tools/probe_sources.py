#!/usr/bin/env python3
"""Live-probe every catalog source adapter and report what actually
answers today (200-with-records / empty / blocked / captcha / dead).

    python3 tools/probe_sources.py [--out report.json] [--interval 1.0]

Probe titles are small and fixed so runs are comparable over time.
Results feed docs/RESEARCH-ACCURACY.md's source matrix; an adapter
that cannot return records without a captcha stays in the codebase
(parser-tested) but out of the default crawl until it clears.
"""
from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "pipeline"))

from ps5saves.adapters import default_adapters  # noqa: E402
from ps5saves.fetcher import PoliteFetcher  # noqa: E402

PROBE_TITLES = ["BCES00006", "BLES01287", "BLUS30001"]


def main(argv=None):
    p = argparse.ArgumentParser(description="Live-probe catalog source adapters")
    p.add_argument("--out", default="")
    p.add_argument("--interval", type=float, default=1.0)
    p.add_argument("--skip", default="search-longtail", help="comma list of adapter names to skip")
    args = p.parse_args(argv)
    skip = {s for s in args.skip.split(",") if s}
    fetcher = PoliteFetcher(min_interval=args.interval)
    report = {"probed_at": int(time.time()), "titles": PROBE_TITLES, "adapters": {}}
    for adapter in default_adapters(fetcher):
        if adapter.name in skip:
            report["adapters"][adapter.name] = {"result": "skipped", "records": 0}
            continue
        t0 = time.time()
        try:
            records = adapter.discover(PROBE_TITLES)
            result = "ok" if records else "empty"
            sample = [r["file_url"] for r in records[:3]]
        except Exception as e:                     # recorded, never hidden
            records, result, sample = [], f"error: {type(e).__name__}: {e}", []
        report["adapters"][adapter.name] = {
            "result": result, "records": len(records), "sample": sample,
            "seconds": round(time.time() - t0, 1),
        }
        print(f"{adapter.name:16} {result:30} records={len(records)}")
        for s in sample:
            print(f"    {s[:110]}")
    report["fetcher_health"] = fetcher.health
    text = json.dumps(report, indent=2)
    if args.out:
        Path(args.out).write_text(text)
    print(f"health: {json.dumps(fetcher.health)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
