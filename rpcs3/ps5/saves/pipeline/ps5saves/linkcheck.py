"""Dead-link audit for catalog rows.

A catalog is only trustworthy if every offered save resolves. This
checker issues polite HEAD (fallback: 1-byte ranged GET) probes with
the shared bot UA, classifies the outcome, and reads the body of
HTML responses just far enough to spot captcha/login walls — a 200
that says "verify you are human" is not a working save link.
"""
from __future__ import annotations

import json
import urllib.error
import urllib.request
from pathlib import Path

from .catalog import is_installable
from .fetcher import USER_AGENT

CAPTCHA_MARKERS = ("captcha", "verify you are human", "are you a robot",
                   "checking your browser", "cloudflare", "attention required", "sign in to continue")


def check_url(url: str, timeout: float = 20.0) -> dict:
    out = {"url": url, "status": 0, "result": "unreachable", "detail": ""}
    if not url:
        out["result"] = "empty"
        return out
    for method in ("HEAD", "GET"):
        req = urllib.request.Request(url, method=method,
                                     headers={"User-Agent": USER_AGENT, "Accept-Encoding": "identity"})
        if method == "GET":
            req.add_header("Range", "bytes=0-2047")
        try:
            with urllib.request.urlopen(req, timeout=timeout) as r:
                out["status"] = r.status
                body = b""
                ctype = (r.headers.get("Content-Type") or "").lower()
                if method == "GET" and "html" in ctype:
                    body = r.read(4096).lower()
                if method == "HEAD" and "html" in ctype and 200 <= r.status < 400:
                    continue                      # 200 HTML may be a captcha wall: sniff the body with GET
                if r.status == 429:
                    out.update(result="rate_limited", detail=r.headers.get("Retry-After", ""))
                elif any(m.encode() in body for m in CAPTCHA_MARKERS):
                    out.update(result="captcha_wall", detail="bot-wall markers in body")
                elif 200 <= r.status < 400:
                    out.update(result="ok", detail=f"HTTP {r.status}")
                else:
                    out.update(result="dead", detail=f"HTTP {r.status}")
                return out
        except urllib.error.HTTPError as e:
            out["status"] = e.code
            if e.code == 405 and method == "HEAD":
                continue                      # HEAD unsupported: retry as GET
            out.update(result="dead" if e.code in (404, 410) else "blocked" if e.code in (401, 403) else "error",
                       detail=f"HTTP {e.code}")
            return out
        except Exception as e:
            out.update(result="unreachable", detail=f"{type(e).__name__}: {e}")
            return out
    return out


def check_catalog_sources(catalog_dir) -> dict:
    catalog_dir = Path(catalog_dir)
    rows = []
    for tj in sorted((catalog_dir / "titles").glob("*.json")):
        for m in json.loads(tj.read_text()):
            url = (m.get("source") or {}).get("url", "")
            rows.append({
                "title_id": m.get("title_id", ""), "id": m.get("id", ""),
                "installable": is_installable(m), "link": check_url(url) if url else {"url": "", "result": "empty", "status": 0, "detail": ""},
            })
    dead_installable = [r for r in rows if r["installable"] and r["link"]["result"] not in ("ok", "empty")]
    return {"rows": rows, "total": len(rows), "dead_installable": len(dead_installable),
            "ok_count": sum(1 for r in rows if r["link"]["result"] == "ok")}
