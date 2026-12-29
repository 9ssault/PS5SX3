"""Polite fetcher: robots.txt, per-host rate limit, Retry-After, backoff.

Reliability rules from the plan, enforced here so no adapter can forget them:
identifiable UA, one request at a time per host by default, honour 429/503,
size cap, and a hard timeout on every call.  No login/paywall/captcha bypass:
a 403 is recorded as a source-health event, never retried around.
"""
from __future__ import annotations

import time
import urllib.error
import urllib.parse
import urllib.request
import urllib.robotparser
from dataclasses import dataclass, field

USER_AGENT = "PS5SX3-SavesBot/1.0 (save catalog ingest; python-urllib)"
MAX_BYTES = 256 * 1024 * 1024          # 256 MiB per file
TIMEOUT = 60


@dataclass
class FetchResult:
    url: str
    status: int = 0
    data: bytes = b""
    error: str = ""
    headers: dict = field(default_factory=dict)

    @property
    def ok(self) -> bool:
        return 200 <= self.status < 300 and not self.error


class RobotsCache:
    def __init__(self):
        self._parsers: dict[str, urllib.robotparser.RobotFileParser | None] = {}

    def allowed(self, url: str) -> bool:
        host = urllib.parse.urlparse(url)
        origin = f"{host.scheme}://{host.netloc}"
        if origin not in self._parsers:
            rp = urllib.robotparser.RobotFileParser()
            rp.set_url(origin + "/robots.txt")
            try:
                rp.read()
                self._parsers[origin] = rp
            except Exception:
                self._parsers[origin] = None      # unreadable robots = treat as allowed, log via caller
        rp = self._parsers[origin]
        return True if rp is None else rp.can_fetch(USER_AGENT, url)


class PoliteFetcher:
    def __init__(self, min_interval=1.0, max_retries=3, max_bytes=MAX_BYTES, robots=True):
        self.min_interval = min_interval
        self.max_retries = max_retries
        self.max_bytes = max_bytes
        self.check_robots = robots
        self.robots = RobotsCache()
        self._last: dict[str, float] = {}
        # per-host health: url host -> counts, for the coverage/health table
        self.health: dict[str, dict] = {}

    def _throttle(self, host: str):
        now = time.monotonic()
        wait = self.min_interval - (now - self._last.get(host, 0.0))
        if wait > 0:
            time.sleep(wait)
        self._last[host] = time.monotonic()

    def _note(self, host: str, status: int):
        h = self.health.setdefault(host, {"ok": 0, "429": 0, "403": 0, "5xx": 0, "err": 0, "last_ok": 0.0})
        if status == 429:
            h["429"] += 1
        elif status == 403:
            h["403"] += 1
        elif 500 <= status < 600:
            h["5xx"] += 1
        elif 200 <= status < 300:
            h["ok"] += 1
            h["last_ok"] = time.time()
        else:
            h["err"] += 1

    def fetch(self, url: str, extra_headers: dict | None = None) -> FetchResult:
        res = FetchResult(url=url)
        host = urllib.parse.urlparse(url).netloc
        if self.check_robots and not self.robots.allowed(url):
            res.error = "robots.txt disallows this URL"
            self._note(host, 0)
            return res
        delay = 1.0
        for attempt in range(self.max_retries + 1):
            self._throttle(host)
            headers = {"User-Agent": USER_AGENT, "Accept-Encoding": "identity"}
            if extra_headers:
                headers.update(extra_headers)
            req = urllib.request.Request(url, headers=headers)
            try:
                with urllib.request.urlopen(req, timeout=TIMEOUT) as r:
                    res.status = r.status
                    res.headers = {k.lower(): v for k, v in r.headers.items()}
                    body = r.read(self.max_bytes + 1)
                    if len(body) > self.max_bytes:
                        res.error = f"exceeds size cap ({self.max_bytes} bytes)"
                        self._note(host, r.status)
                        return res
                    res.data = body
                    self._note(host, r.status)
                    return res
            except urllib.error.HTTPError as e:
                res.status = e.code
                self._note(host, e.code)
                res.headers = {k.lower(): v for k, v in (e.headers or {}).items()}
                if e.code in (429, 503) and attempt < self.max_retries:
                    retry_after = res.headers.get("retry-after", "")
                    wait = float(retry_after) if retry_after.isdigit() else delay
                    time.sleep(min(wait, 300))
                    delay *= 2
                    continue
                res.error = f"HTTP {e.code}"
                return res
            except Exception as e:                            # timeouts, DNS, resets
                self._note(host, 0)
                if attempt < self.max_retries:
                    time.sleep(delay)
                    delay *= 2
                    continue
                res.error = f"{type(e).__name__}: {e}"
                return res
        return res

    def fetch_text(self, url: str, extra_headers: dict | None = None) -> FetchResult:
        r = self.fetch(url, extra_headers=extra_headers)
        if r.ok:
            r.data = r.data.decode("utf-8", "replace").encode("utf-8")   # normalise
        return r
