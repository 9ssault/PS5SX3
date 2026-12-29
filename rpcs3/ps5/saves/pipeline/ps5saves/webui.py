"""Static catalog browser page in the PS3 XMB look.

Two jobs: a sleek face for the catalog (deep-water blues, wave strip,
cyan accents — mirroring shelf/shelf_saves_theme.h) and a hard rule —
only installable rows get a download button. Needs-decrypt rows are
listed with their state and source, never as one-click downloads.
"""
from __future__ import annotations

import base64
import html
import json
import zipfile
from pathlib import Path

from .catalog import QUALITY_TIER, is_installable, quality_of

TIER_LABEL = {"smoke_tested": "Verified", "community": "Community verified",
              "static": "Static checked", "unverified": "Unverified"}


def _icon_uri(catalog_dir: Path, manifest):
    sha = manifest.get("blob_sha256")
    if not sha:
        return ""
    blob = catalog_dir / "blobs" / "sha256" / sha[:2] / f"{sha}.zip"
    if not blob.exists():
        return ""
    try:
        with zipfile.ZipFile(blob) as zf:
            for n in zf.namelist():
                if n.upper().endswith("ICON0.PNG") and zf.getinfo(n).file_size <= 65536:
                    return "data:image/png;base64," + base64.b64encode(zf.read(n)).decode()
    except Exception:
        return ""
    return ""


def _badge(manifest) -> tuple[str, str]:
    if not is_installable(manifest):
        state = manifest.get("decrypt", {}).get("state", "unknown")
        if state == "needs_decrypt":
            return "Needs Apollo decrypt", "blocked"
        return "Not installable", "blocked"
    q = quality_of(manifest)
    return TIER_LABEL.get(q, q), ("verified" if QUALITY_TIER.get(q, 3) <= 1 else "provisional")


def generate(catalog_dir, out_path) -> dict:
    catalog_dir = Path(catalog_dir)
    rows = []
    for tj in sorted((catalog_dir / "titles").glob("*.json")):
        try:
            rows.extend(json.loads(tj.read_text()))
        except Exception:
            continue                      # unreadable shard: skip, never crash the page
    rows.sort(key=lambda m: (not is_installable(m), QUALITY_TIER.get(quality_of(m), 3),
                             m.get("title_id", ""), m.get("id", "")))
    installable = sum(1 for m in rows if is_installable(m))
    cards = []
    for m in rows:
        label, cls = _badge(m)
        title = html.escape(m.get("title") or m.get("title_id", "?"))
        icon = _icon_uri(catalog_dir, m)
        icon_html = (f'<img class="icon" alt="" src="{icon}">' if icon else
                     f'<div class="icon tile">{html.escape((m.get("title_id") or "?")[:2])}</div>')
        blob = m.get("blob_sha256", "")
        dl = ""
        if is_installable(m) and blob:
            dl = (f'<a class="dl" href="blobs/sha256/{blob[:2]}/{blob}.zip" download>Download save</a>')
        src = html.escape((m.get("source") or {}).get("url", ""), quote=True)
        src_html = f'<a class="src" href="{src}" rel="noopener" target="_blank">Source</a>' if src else ""
        meta_bits = [html.escape(m.get("title_id", "")),
                     html.escape(m.get("region", "")),
                     html.escape(m.get("game_version", "")),
                     f'{int(m.get("size", 0) / 1024)} KB' if m.get("size") else ""]
        meta = " · ".join(x for x in meta_bits if x)
        desc = html.escape(m.get("description", "") or m.get("notes", ""))
        cards.append(f"""<article class="card" data-title="{html.escape((m.get('title') or '').lower(), quote=True)} {html.escape(m.get('title_id','').lower(), quote=True)}" data-installable="{1 if is_installable(m) else 0}">
  {icon_html}
  <div class="body"><h3>{title}</h3><p class="meta">{meta}</p><p class="desc">{desc}</p>
  <p class="row"><span class="badge {cls}">{label}</span>{dl}{src_html}</p></div></article>""")
    page = _PAGE.replace("%%COUNT%%", str(installable)).replace("%%TOTAL%%", str(len(rows))) \
                .replace("%%CARDS%%", "\n".join(cards))
    Path(out_path).write_text(page.encode("utf-8", "replace").decode("utf-8"))
    return {"rows": len(rows), "installable": installable, "out": str(out_path)}


_PAGE = """<!DOCTYPE html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>PS5SX3 Saves</title>
<style>
:root{--accent:#57c7ff;--text:#f2f7ff;--muted:#a9c3de}
*{box-sizing:border-box} body{margin:0;font-family:"Segoe UI",system-ui,sans-serif;color:var(--text);
 background:linear-gradient(180deg,#071838 0%,#0b2a55 45%,#123d74 100%);min-height:100vh}
.wave{position:fixed;left:0;right:0;bottom:0;height:210px;pointer-events:none;opacity:.55}
.wave svg{position:absolute;bottom:0;width:110%;height:100%}
@keyframes drift{from{transform:translateX(0)}to{transform:translateX(-4%)}}
.w1{animation:drift 26s ease-in-out infinite alternate}.w2{animation:drift 38s ease-in-out infinite alternate-reverse}
main{max-width:1180px;margin:0 auto;padding:44px 24px 160px;position:relative}
h1{font-size:42px;font-weight:300;letter-spacing:.5px;margin:0 0 6px;text-shadow:0 0 22px rgba(87,199,255,.45)}
.sub{color:var(--muted);margin:0 0 24px}
.controls{display:flex;gap:12px;flex-wrap:wrap;margin-bottom:22px}
input[type=search]{flex:1;min-width:240px;padding:12px 16px;border-radius:24px;border:1px solid #3d6ea8;background:rgba(7,24,56,.75);color:var(--text);font-size:16px}
select{padding:12px 14px;border-radius:24px;border:1px solid #3d6ea8;background:rgba(7,24,56,.75);color:var(--text)}
.grid{display:grid;grid-template-columns:repeat(auto-fill,minmax(330px,1fr));gap:16px}
.card{display:flex;gap:14px;background:rgba(16,38,71,.82);border:1px solid #3d6ea8;border-radius:18px;padding:16px;box-shadow:0 6px 24px rgba(0,0,0,.35)}
.card:hover{border-color:var(--accent)}
.icon{width:64px;height:64px;border-radius:12px;flex:none;background:#0b2a55}
.tile{display:flex;align-items:center;justify-content:center;font-size:22px;color:var(--accent)}
h3{margin:0 0 4px;font-size:19px;font-weight:600}
.meta{margin:0;color:var(--muted);font-size:13px}.desc{margin:6px 0 10px;color:#cfe2f5;font-size:14px}
.badge{font-size:12px;padding:3px 10px;border-radius:12px;border:1px solid}
.badge.verified{color:#5ee88a;border-color:#5ee88a}.badge.provisional{color:#ffc957;border-color:#ffc957}
.badge.blocked{color:#ff7a6b;border-color:#ff7a6b}
.dl{margin-left:10px;color:#071838;background:var(--accent);padding:5px 12px;border-radius:14px;text-decoration:none;font-weight:600;font-size:13px}
.src{margin-left:10px;color:var(--accent);font-size:13px}
footer{color:var(--muted);font-size:13px;margin-top:26px}
</style></head><body>
<div class="wave" aria-hidden="true">
<svg class="w2" viewBox="0 0 1200 210" preserveAspectRatio="none"><path d="M0,150 C300,90 700,200 1200,120 L1200,210 L0,210 Z" fill="#0e3363"/></svg>
<svg class="w1" viewBox="0 0 1200 210" preserveAspectRatio="none"><path d="M0,180 C350,120 800,220 1200,150 L1200,210 L0,210 Z" fill="#1d5c9e" opacity=".7"/></svg>
</div>
<main>
<h1>PS5SX3 Saves</h1>
<p class="sub">%%COUNT%% installable saves · %%TOTAL%% catalogued · every download hash-verified and deep-checked before install</p>
<div class="controls"><input type="search" id="q" placeholder="Search title or title ID…">
<select id="scope"><option value="all">All saves</option><option value="1">Installable only</option><option value="0">Needs work</option></select></div>
<section class="grid" id="grid">
%%CARDS%%
</section>
<footer>PS5SX3 save catalog · saves are verified against RPCS3's own save-listing rules before they are offered for download.</footer>
</main>
<script>
const q=document.getElementById('q'),scope=document.getElementById('scope'),cards=[...document.querySelectorAll('.card')];
function filt(){const t=q.value.toLowerCase();cards.forEach(c=>{const okT=c.dataset.title.includes(t);const okS=scope.value==='all'||c.dataset.installable===scope.value;c.style.display=(okT&&okS)?'':'none';});}
q.addEventListener('input',filt);scope.addEventListener('change',filt);
</script></body></html>
"""
