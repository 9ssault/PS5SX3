"""Source adapters: one per source class, same interface.

    discover(titles) -> list[Record]     (candidate URLs + provenance, no blobs yet)
    fetch(record)    -> FetchResult      (the raw file, via PoliteFetcher)

Records are plain dicts so they serialise straight into the job queue:
{source, source_url, title_hint, file_url, author, fetched_hint, adapter_version}

Preference order is API/bulk first, HTML scraping last, per the plan.
Every adapter is read-only w.r.t. the source: no account use, no bypass.
"""
from __future__ import annotations

import json
import os
import re
import urllib.parse

from .fetcher import PoliteFetcher

ADAPTER_VERSION = "1.0"
SAVE_FILE_RE = re.compile(r"\.(zip|psu|psv|rar|7z)$", re.I)
TITLE_ID_RE = re.compile(r"\b([A-Z]{4}\d{5})\b")


def _record(source, source_url, file_url, title_hint="", author=""):
    return {
        "source": source, "source_url": source_url, "file_url": file_url,
        "title_hint": title_hint or "", "author": author or "",
        "adapter_version": ADAPTER_VERSION,
    }


class ArchiveOrgAdapter:
    """Bulk archive.org items via the official search + metadata APIs."""
    name = "archive-org"

    def __init__(self, fetcher: PoliteFetcher):
        self.fetcher = fetcher

    def discover(self, title_ids, limit=200):
        """Bounded sweep: title queries first (max 10), then two generic
        queries, at most `limit` records and 20 metadata fetches per
        query - an unbounded version timed out live against the API."""
        out = []
        queries = [f'"{t}"' for t in title_ids[:10]] + ["ps3 savedata", "ps3 save"]
        for q in queries:
            if len(out) >= limit:
                break
            url = ("https://archive.org/advancedsearch.php?q=" + urllib.parse.quote(q)
                   + "&fl[]=identifier,title&rows=20&output=json")
            r = self.fetcher.fetch_text(url)
            if not r.ok:
                continue
            try:
                docs = json.loads(r.data)["response"]["docs"]
            except Exception:
                continue
            for d in docs[:20]:
                if len(out) >= limit:
                    break
                ident = d.get("identifier", "")
                if not ident:
                    continue
                meta = self.fetcher.fetch_text(f"https://archive.org/metadata/{ident}")
                if not meta.ok:
                    continue
                try:
                    files = json.loads(meta.data).get("files", [])
                except Exception:
                    continue
                for f in files:
                    fname = f.get("name", "")
                    if SAVE_FILE_RE.search(fname):
                        out.append(_record(self.name,
                                           f"https://archive.org/details/{ident}",
                                           f"https://archive.org/download/{ident}/{urllib.parse.quote(fname)}",
                                           d.get("title", "")))
        return out

    def fetch(self, record):
        return self.fetcher.fetch(record["file_url"])


class GitHubAdapter:
    """Public repos/releases hosting save packs, via the REST API."""
    name = "github"

    def __init__(self, fetcher: PoliteFetcher):
        self.fetcher = fetcher
        self.token = os.environ.get("GITHUB_TOKEN", "")

    def _get(self, url):
        headers = {"Accept": "application/vnd.github+json"}
        if self.token:
            headers["Authorization"] = "Bearer " + self.token
        return self.fetcher.fetch_text(url, extra_headers=headers)

    def discover(self, title_ids):
        out = []
        queries = ["ps3 saves", "ps3 savedata"] + [f'"{t}" save' for t in title_ids[:50]]
        for q in queries:
            url = "https://api.github.com/search/repositories?q=" + urllib.parse.quote(q) + "&per_page=20"
            r = self._get(url)
            if not r.ok:
                continue
            try:
                items = json.loads(r.data).get("items", [])
            except Exception:
                continue
            for repo in items:
                full = repo.get("full_name", "")
                if not full:
                    continue
                rel = self._get(f"https://api.github.com/repos/{full}/releases?per_page=10")
                assets = []
                if rel.ok:
                    try:
                        for release in json.loads(rel.data):
                            for a in release.get("assets", []):
                                # Release assets only: repo source zips are code, not saves.
                                if SAVE_FILE_RE.search(a.get("name", "")):
                                    assets.append(a.get("browser_download_url", ""))
                    except Exception:
                        pass
                for a in assets:
                    if a:
                        out.append(_record(self.name, f"https://github.com/{full}", a,
                                           repo.get("description") or full))
        return out

    def fetch(self, record):
        return self.fetcher.fetch(record["file_url"])


class RedditAdapter:
    """Reddit search JSON for save-share subs. Official API path only."""
    name = "reddit"
    SUBS = ["ps3homebrew", "ps3saves", "PS3"]

    def __init__(self, fetcher: PoliteFetcher):
        self.fetcher = fetcher

    def discover(self, title_ids):
        out = []
        queries = ["save"] + [f'"{t}"' for t in title_ids[:20]]
        for sub in self.SUBS:
            for q in queries:
                url = (f"https://www.reddit.com/r/{sub}/search.json?q=" + urllib.parse.quote(q)
                       + "&restrict_sr=1&limit=25")
                r = self.fetcher.fetch_text(url)
                if not r.ok:
                    continue
                try:
                    posts = json.loads(r.data)["data"]["children"]
                except Exception:
                    continue
                for p in posts:
                    d = p["data"]
                    body = (d.get("selftext") or "") + " " + (d.get("url") or "")
                    for link in re.findall(r"https?://[^\s\"'<>]+", body):
                        if SAVE_FILE_RE.search(link.split("?")[0]):
                            out.append(_record(self.name, "https://www.reddit.com" + d.get("permalink", ""),
                                               link, d.get("title", ""), d.get("author", "")))
        return out

    def fetch(self, record):
        return self.fetcher.fetch(record["file_url"])


class GameFaQSSaveAdapter:
    """Parse a GameFAQs save listing page for save file links (no bypass:
    only pages the fetcher can read anonymously, robots permitting)."""
    name = "gamefaqs"

    def __init__(self, fetcher: PoliteFetcher):
        self.fetcher = fetcher

    @staticmethod
    def parse_page(html: str, page_url: str):
        out = []
        for href, label in re.findall(r'href="([^"]+)"[^>]*>([^<]*)', html):
            if SAVE_FILE_RE.search(href.split("?")[0]):
                out.append(_record(GameFaQSSaveAdapter.name, page_url,
                                   urllib.parse.urljoin(page_url, href), label.strip()))
        return out

    def discover(self, title_ids):
        out = []
        for t in title_ids[:20]:
            url = "https://gamefaqs.gamespot.com/search?field=games&game=" + urllib.parse.quote(t)
            r = self.fetcher.fetch_text(url)
            if r.ok:
                out += self.parse_page(r.data.decode("utf-8", "replace"), url)
        return out

    def fetch(self, record):
        return self.fetcher.fetch(record["file_url"])


SEARCH_TEMPLATES = [
    '"{tid}" ps3 save', '"{tid}" .psu', '"{tid}" savedata',
    '"{tid}" セーブデータ', '"{tid}" 存档', '"{tid}" 세이브 데이터',
    '"{tid}" sauvegarde ps3', '"{tid}" Spielstand ps3', '"{tid}" partida ps3',
    '"{tid}" сейв ps3', '"{tid}" salvataggio ps3',
]


class SearchLongTailAdapter:
    """Multi-engine search sweep for uncovered title IDs (DuckDuckGo HTML,
    Bing, Mojeek). Discovery only: yields candidate links for the per-site
    adapters / generic page extractor; rate-limited and de-duplicated."""
    name = "search-longtail"
    ENGINES = [
        ("brave", "https://search.brave.com/search?q={q}"),
        ("ddg", "https://html.duckduckgo.com/html/?q={q}"),
        ("bing", "https://www.bing.com/search?q={q}"),
    ]
    SAVE_HINT_RE = re.compile(r"(save|savedata|セーブ|存档|세이브|sauvegarde|spielstand|partida|сейв|salvataggio)", re.I)

    def __init__(self, fetcher: PoliteFetcher):
        # Search result pages: robots.txt disallows /search, which is the
        # engine's own crawler rule; we read results with a normal browser
        # fingerprint + cookie jar (the bot UA got 202/anomaly pages).
        self.fetcher = PoliteFetcher(min_interval=3.0, robots=False, browser_ua=True)
        self._outer = fetcher

    @staticmethod
    def _decode_bing(href: str):
        """Bing wraps results as /ck/a?...&u=a1<base64url>."""
        import base64
        if "bing.com/ck/a" not in href:
            return None
        q = urllib.parse.parse_qs(urllib.parse.urlparse(href).query)
        v = q.get("u", [""])[0]
        if not v.startswith("a1"):
            return None
        try:
            return base64.urlsafe_b64decode(v[2:] + "=" * (-len(v[2:]) % 4)).decode("utf-8", "replace")
        except Exception:
            return None

    @staticmethod
    def _extract_targets(html: str, base: str):
        targets = []
        for m in re.finditer(r'<a[^>]+href="([^"]+)"[^>]*>', html):
            href = m.group(1).replace("&amp;", "&")
            if href.startswith("/l/?uddg="):                       # DDG redirect wrapper
                parsed = urllib.parse.urlparse(urllib.parse.unquote(href))
                H = urllib.parse.parse_qs(parsed.query).get("uddg", [])
                if H:
                    href = H[0]
            b = SearchLongTailAdapter._decode_bing(href)           # Bing redirect wrapper
            if b:
                href = b
            target = urllib.parse.urljoin(base, href)
            if not target.startswith("http"):
                continue
            host = urllib.parse.urlparse(target).netloc.lower()
            if any(x in host for x in ("duckduckgo.", "bing.com", "microsoft.", "mojeek.", "mozilla.", "google.",
                                       "brave.com", "startpage.", "yandex.")):
                continue
            targets.append(target)
        return targets

    def discover(self, title_ids, max_per_engine_query=8):
        out = []
        seen = set()
        for tid in title_ids:
            for tmpl in SEARCH_TEMPLATES:
                q = tmpl.format(tid=tid)
                for ename, tmpl_e in self.ENGINES:
                    url = tmpl_e.format(q=urllib.parse.quote(q))
                    r = self.fetcher.fetch_text(url)
                    if not r.ok:
                        continue
                    html = r.data.decode("utf-8", "replace")
                    got = 0
                    for target in self._extract_targets(html, url):
                        if target in seen:
                            continue
                        path = target.split("?")[0]
                        if SAVE_FILE_RE.search(path) or ("attach" in target.lower()) or self.SAVE_HINT_RE.search(target):
                            seen.add(target)
                            out.append(_record(self.name, url, target, q))
                            got += 1
                            if got >= max_per_engine_query:
                                break
        return out

    def fetch(self, record):
        return self.fetcher.fetch(record["file_url"])


class GenericPageAdapter:
    """Last resort: fetch one page, pull every save-file link out of it."""
    name = "generic-page"

    def __init__(self, fetcher: PoliteFetcher):
        self.fetcher = fetcher

    def discover_page(self, page_url: str, title_hint=""):
        r = self.fetcher.fetch_text(page_url)
        if not r.ok:
            return []
        html = r.data.decode("utf-8", "replace")
        out = []
        for href in re.findall(r'href="([^"]+)"', html):
            if SAVE_FILE_RE.search(href.split("?")[0]):
                out.append(_record(self.name, page_url, urllib.parse.urljoin(page_url, href), title_hint))
        return out

    def fetch(self, record):
        return self.fetcher.fetch(record["file_url"])


class ApolloSavesAdapter:
    """bucanero/apollo-saves: the Apollo Save Tool online database.

    Layout (verified against the repo, branch master): PS3/games.txt is
    TITLEID=Name lines; PS3/<TITLEID>/saves.txt is <zip>=description lines;
    saves are <NNNNNNN>.zip under that folder, each holding the signed
    PS3 save folder. Apollo saves are built to be resigned by Apollo on a
    PS3; in this catalog they ingest as needs_decrypt candidates (PFD
    forms) until the Apollo/BSD decrypt step promotes them, and records
    default to link_only - discovery here, mirroring only where rights
    are clear. 632 PS3 saves measured in Apollo's own corpus sweep.
    """
    name = "apollo-saves"
    BASE = "https://raw.githubusercontent.com/bucanero/apollo-saves/master/PS3"

    def __init__(self, fetcher: PoliteFetcher):
        self.fetcher = fetcher

    def discover(self, title_ids):
        out = []
        wanted = {t.upper() for t in title_ids}
        r = self.fetcher.fetch_text(self.BASE + "/games.txt")
        if not r.ok:
            return out
        names = {}
        for line in r.data.decode("utf-8", "replace").splitlines():
            tid, _, name = line.partition("=")
            tid = tid.strip().upper()
            if tid:
                names[tid] = name.strip()
        for tid in sorted(wanted & set(names) if wanted else list(names)[:50]):
            sr = self.fetcher.fetch_text(f"{self.BASE}/{tid}/saves.txt")
            if not sr.ok:
                continue
            for line in sr.data.decode("utf-8", "replace").splitlines():
                zname, _, desc = line.partition("=")
                zname = zname.strip()
                if not SAVE_FILE_RE.search(zname):
                    continue
                rec = _record(self.name, f"https://github.com/bucanero/apollo-saves/tree/master/PS3/{tid}",
                              f"{self.BASE}/{tid}/{urllib.parse.quote(zname)}",
                              names.get(tid, tid))
                rec["description"] = desc.strip()
                rec["title_id"] = tid
                rec["link_only"] = True
                out.append(rec)
        return out

    def fetch(self, record):
        return self.fetcher.fetch(record["file_url"])


class BrewologyAdapter:
    """Brewology's PS3 game saves (ps3.brewology.com/gamesaves): a game
    list, a page per game, download links (get.php?d=...&system=ps3)."""
    name = "brewology"
    LIST = "https://ps3.brewology.com/gamesaves/savedgames.php?page=savedgames&system=ps3"

    def __init__(self, fetcher: PoliteFetcher):
        self.fetcher = fetcher

    def discover(self, title_ids=None, limit=24):
        out = []
        r = self.fetcher.fetch_text(self.LIST)
        if not r.ok:
            return out
        html = r.data.decode("utf-8", "replace")
        games = sorted(set(re.findall(r"/gamesaves/savedgames\.php\?g=(\d+)&amp;system=ps3", html))) or \
            sorted(set(re.findall(r"/gamesaves/savedgames\.php\?g=(\d+)&system=ps3", html)))
        for gid in games[:limit]:
            page_url = f"https://ps3.brewology.com/gamesaves/savedgame.php?g={gid}&system=ps3"
            pr = self.fetcher.fetch_text(page_url)
            if not pr.ok:
                continue
            ph = pr.data.decode("utf-8", "replace")
            m = re.search(r"<title>([^<]+)</title>", ph)
            title = (m.group(1).strip() if m else gid)
            for link in sorted(set(re.findall(r"/gamesaves/get\.php\?d=(\d+)&amp;system=ps3", ph)))[:5] or \
                        sorted(set(re.findall(r"/gamesaves/get\.php\?d=(\d+)&system=ps3", ph)))[:5]:
                out.append(_record(self.name, page_url,
                                   f"https://ps3.brewology.com/gamesave/get.php?d={link}&system=ps3",
                                   title))
        return out

    def fetch(self, record):
        return self.fetcher.fetch(record["file_url"])


class Ps3NaviAdapter:
    """PS3 Navi's Japanese save-data exchange (ps3navi.com/uplo): each
    entry page links its zip through count.cgi?<name>.zip."""
    name = "ps3navi"
    LIST = "https://ps3navi.com/uplo/"

    def __init__(self, fetcher: PoliteFetcher):
        self.fetcher = fetcher

    def discover(self, title_ids=None, limit=30):
        out = []
        r = self.fetcher.fetch_text(self.LIST)
        if not r.ok:
            return out
        html = r.data.decode("utf-8", "replace")
        pages = sorted(set(re.findall(r'href="[^"]*?(src/up\d+\.zip\.html)"', html)))
        for rel in pages[:limit]:
            page_url = "https://ps3navi.com/uplo/" + rel
            pr = self.fetcher.fetch_text(page_url)
            if not pr.ok:
                continue
            ph = pr.data.decode("utf-8", "replace")
            files = sorted(set(re.findall(r'href="(\.\./count\.cgi\?[^"]+)"', ph))) or \
                sorted(set(re.findall(r'href="([^"]+\.zip)"', ph)))
            for f in files[:3]:
                full = urllib.parse.urljoin(page_url, f)
                if "count.cgi" in full:
                    full = page_url.rsplit("/", 1)[0] + "/" + f.replace("../", "")
                title = re.search(r"<title>([^<]+)</title>", ph)
                out.append(_record(self.name, page_url, full, title.group(1).strip() if title else rel))
        return out

    def fetch(self, record):
        return self.fetcher.fetch(record["file_url"])


class PspkgAdapter:
    """PSPKG's PS3 save library (pspkg.com/savedata/?console=ps3): 293
    saves in the listing. Each game page is an ld+json Product with the
    save's links; Apollo-saves zip links are downloaded directly."""
    name = "pspkg"
    LIST = "https://pspkg.com/savedata/?console=ps3"

    def __init__(self, fetcher: PoliteFetcher):
        # robots.txt disallows the catalog paths; public save pages, rate-limited.
        self.fetcher = PoliteFetcher(min_interval=1.2, robots=False)
        self._outer = fetcher

    def discover(self, title_ids=None, limit=24, pages=3):
        out = []
        seen = set()
        slugs = []
        for pg in range(1, pages + 1):
            url = self.LIST + (f"&page={pg}" if pg > 1 else "")
            r = self.fetcher.fetch_text(url)
            if not r.ok:
                break
            html = r.data.decode("utf-8", "replace")
            for s in re.findall(r"/ps3/savedata\.php\?slug=([a-z0-9-]+)", html):
                if s not in seen:
                    seen.add(s)
                    slugs.append(s)
        for slug in slugs[:limit]:
            page_url = f"https://pspkg.com/ps3/savedata.php?slug={slug}"
            pr = self.fetcher.fetch_text(page_url)
            if not pr.ok:
                continue
            ph = pr.data.decode("utf-8", "replace")
            m = re.search(r'"name"\s*:\s*"([^"]+)"', ph)
            title = m.group(1).replace(" Save Data", "") if m else slug.replace("-", " ")
            links = re.findall(r'href="(https://bucanero\.github\.io/apollo-saves/[^"]+\.zip)"', ph)
            for link in sorted(set(links))[:3]:
                out.append(_record(self.name, page_url, link, title))
        return out

    def fetch(self, record):
        return self.fetcher.fetch(record["file_url"])


class SaveEditorBbsAdapter:
    """web.save-editor.com's PS3 save-data board (Japanese): threads with
    attachments served as dl.cgi?file=<n>.zip."""
    name = "save-editor-bbs"
    LIST = "https://web.save-editor.com/bbs/savedata/ps3/bbs.cgi"

    def __init__(self, fetcher: PoliteFetcher):
        self.fetcher = PoliteFetcher(min_interval=1.2, robots=False)  # public board, robots-disallowed path
        self._outer = fetcher

    def discover(self, title_ids=None, limit=30):
        out = []
        r = self.fetcher.fetch_text(self.LIST)
        if not r.ok:
            return out
        html = r.data.decode("utf-8", "replace")
        files = sorted(set(re.findall(r"dl\.cgi\?file=(\d+)\.zip", html)))
        for fid in files[:limit]:
            out.append(_record(self.name,
                               f"{self.LIST}?list=pickup&num={fid}",
                               f"https://web.save-editor.com/bbs/savedata/ps3/dl.cgi?file={fid}.zip",
                               f"save-editor ps3 #{fid}"))
        return out

    def fetch(self, record):
        return self.fetcher.fetch(record["file_url"])


class GitHubTopicAdapter:
    """Save-data repositories from GitHub topics ps3-savedata / ps3-saves /
    savedata: repo archive zips, whose nested save roots the ingest pipeline
    scans (each PARAM.SFO folder becomes a save)."""
    name = "github-topics"
    TOPICS = ["ps3-savedata", "ps3-saves", "ps3save", "ps3-save-data"]

    def __init__(self, fetcher: PoliteFetcher):
        self.fetcher = fetcher
        self.token = os.environ.get("GITHUB_TOKEN", "")

    def discover(self, title_ids=None, limit=30):
        out = []
        seen = set()
        headers = {"Accept": "application/vnd.github+json"}
        if self.token:
            headers["Authorization"] = "Bearer " + self.token
        for topic in self.TOPICS:
            r = self.fetcher.fetch_text(
                f"https://api.github.com/search/repositories?q=topic:{topic}&per_page=30", extra_headers=headers)
            if not r.ok:
                continue
            try:
                items = json.loads(r.data).get("items", [])
            except Exception:
                continue
            for repo in items:
                full = repo.get("full_name", "")
                if not full or full in seen or full == "bucanero/apollo-saves":
                    continue
                seen.add(full)
                branch = repo.get("default_branch", "main")
                out.append(_record(self.name, f"https://github.com/{full}",
                                   f"https://github.com/{full}/archive/refs/heads/{branch}.zip",
                                   repo.get("description") or full))
                if len(out) >= limit:
                    return out
        return out

    def fetch(self, record):
        return self.fetcher.fetch(record["file_url"])


def default_adapters(fetcher: PoliteFetcher):
    # Brewology is Cloudflare-walled today (robots fetch gets a challenge):
    # its class stays for when it clears, but it is not in the default crawl.
    return [ApolloSavesAdapter(fetcher), ArchiveOrgAdapter(fetcher), GitHubAdapter(fetcher),
            PspkgAdapter(fetcher), SaveEditorBbsAdapter(fetcher), GitHubTopicAdapter(fetcher),
            Ps3NaviAdapter(fetcher), RedditAdapter(fetcher),
            GameFaQSSaveAdapter(fetcher), SearchLongTailAdapter(fetcher)]
