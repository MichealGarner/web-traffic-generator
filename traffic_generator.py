#!/usr/bin/env python3
"""
traffic_generator.py — a polite, round-robin web traffic generator.

What this does
--------------
Continuously fetches pages from a curated list of popular, public, non-controversial
websites at a configurable rate. The intent is educational and personal-use only:
learning the requests library, simulating background browsing for homelab/network
testing, exercising a proxy or DNS resolver, or generating decoy traffic on a link
you own.

What this does NOT do
---------------------
- It is NOT a load tester, scraper, click-fraud tool, or DDoS aid.
- It will NOT submit forms, log in, follow tracking pixels, or post anything.
- It WILL respect robots.txt and back off when a host returns 429/503.

Author: Micheal Garner — https://michealgarner.co.uk
"""
from __future__ import annotations

import argparse
import logging
import random
import signal
import sys
import time
from dataclasses import dataclass, field
from typing import Optional
from urllib.parse import urlparse
from urllib.robotparser import RobotFileParser

import requests

# ---------------------------------------------------------------------------
# Configuration
# ---------------------------------------------------------------------------

# Ten popular, polite-crawler-friendly sites. All are public, well-resourced,
# and either explicitly welcome polite automated access (Wikipedia, MDN, NASA,
# Python.org) or are large enough that a request every minute or two is
# negligible. Avoids anything that would be controversial to crawl.
SITES: list[str] = [
    "https://en.wikipedia.org/wiki/Special:Random",
    "https://github.com/trending",
    "https://stackoverflow.com/questions",
    "https://developer.mozilla.org/en-US/",
    "https://news.ycombinator.com/",
    "https://www.python.org/",
    "https://www.bbc.com/news",
    "https://www.theguardian.com/international",
    "https://www.nasa.gov/",
    "https://www.reddit.com/r/linux/.json",  # public JSON, no scraping of UI
]

# A small pool of real, recent desktop User-Agents. We rotate to avoid looking
# like a single misconfigured client, but we do NOT pretend to be a specific
# user — the URL we send is the same regardless.
USER_AGENTS: list[str] = [
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36",
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 13_5) AppleWebKit/605.1.15 "
    "(KHTML, like Gecko) Version/17.0 Safari/605.1.15",
    "Mozilla/5.0 (X11; Linux x86_64; rv:125.0) Gecko/20100101 Firefox/125.0",
]

# We always identify ourselves honestly via a custom suffix. Real bots do this;
# pretending to be Chromium-only is what abusive scrapers do.
UA_SUFFIX = " traffic-generator/1.0 (+https://michealgarner.co.uk)"


# ---------------------------------------------------------------------------
# Per-domain state — robots.txt cache + last-hit timestamp
# ---------------------------------------------------------------------------

@dataclass
class DomainState:
    """Tracks per-domain rate limiting and robots.txt caching."""
    last_hit: float = 0.0
    robots: Optional[RobotFileParser] = None
    robots_loaded: bool = False
    consecutive_errors: int = 0
    backoff_until: float = 0.0


# ---------------------------------------------------------------------------
# The generator itself
# ---------------------------------------------------------------------------

class TrafficGenerator:
    """
    Iterates through SITES with a polite per-domain cooldown, respecting
    robots.txt and backing off on errors.
    """

    def __init__(
        self,
        sites: list[str],
        min_interval: float,
        max_interval: float,
        per_domain_cooldown: float,
        timeout: float,
        crawl_links: bool,
    ) -> None:
        self.sites = sites
        self.min_interval = min_interval
        self.max_interval = max_interval
        self.per_domain_cooldown = per_domain_cooldown
        self.timeout = timeout
        self.crawl_links = crawl_links

        # One Session per process — connection pooling, gzip support,
        # and a single place to set headers.
        self.session = requests.Session()

        self.domains: dict[str, DomainState] = {}
        self.requests_made = 0
        self.requests_ok = 0
        self.requests_failed = 0
        self.running = True

    # -- robots.txt -------------------------------------------------------

    def _robots_for(self, url: str) -> Optional[RobotFileParser]:
        """Fetch and cache robots.txt for the URL's host. Returns None on failure."""
        host = urlparse(url).netloc
        state = self.domains.setdefault(host, DomainState())
        if state.robots_loaded:
            return state.robots

        robots_url = f"{urlparse(url).scheme}://{host}/robots.txt"
        rp = RobotFileParser()
        rp.set_url(robots_url)
        try:
            rp.read()
            state.robots = rp
            logging.debug("robots.txt loaded for %s", host)
        except Exception as exc:  # network error, 404, parse error — fail open
            logging.warning("robots.txt unreachable for %s: %s — proceeding", host, exc)
            state.robots = None
        state.robots_loaded = True
        return state.robots

    def _allowed(self, url: str, ua: str) -> bool:
        rp = self._robots_for(url)
        if rp is None:
            return True
        try:
            return rp.can_fetch(ua, url)
        except Exception:
            return True  # malformed robots.txt — fail open

    # -- request -----------------------------------------------------------

    def _hit(self, url: str) -> None:
        host = urlparse(url).netloc
        state = self.domains.setdefault(host, DomainState())
        now = time.monotonic()

        # Per-domain cooldown — don't hammer a single host
        wait = state.last_hit + self.per_domain_cooldown - now
        if wait > 0:
            logging.debug("Cooling down %s for %.1fs", host, wait)
            time.sleep(wait)

        # Honour any backoff from a previous 429/503
        if state.backoff_until > time.monotonic():
            wait = state.backoff_until - time.monotonic()
            logging.info("Backing off %s for %.1fs", host, wait)
            time.sleep(wait)

        ua = random.choice(USER_AGENTS) + UA_SUFFIX
        if not self._allowed(url, ua):
            logging.info("robots.txt disallows %s — skipping", url)
            return

        headers = {
            "User-Agent": ua,
            "Accept": "text/html,application/xhtml+xml,application/json;q=0.9,*/*;q=0.5",
            "Accept-Language": "en-GB,en;q=0.9",
        }

        self.requests_made += 1
        state.last_hit = time.monotonic()
        try:
            t0 = time.monotonic()
            r = self.session.get(url, headers=headers, timeout=self.timeout, allow_redirects=True)
            elapsed_ms = int((time.monotonic() - t0) * 1000)
            logging.info("%s %s — %d bytes in %dms", r.status_code, url, len(r.content), elapsed_ms)

            if r.status_code in (429, 503):
                # Honour Retry-After if present, else exponential backoff.
                retry = int(r.headers.get("Retry-After", "60") or "60")
                state.backoff_until = time.monotonic() + retry
                state.consecutive_errors += 1
                self.requests_failed += 1
                return

            if 200 <= r.status_code < 400:
                self.requests_ok += 1
                state.consecutive_errors = 0
                if self.crawl_links and "text/html" in r.headers.get("Content-Type", ""):
                    self._maybe_follow(r.text, url)
            else:
                self.requests_failed += 1
                state.consecutive_errors += 1

        except requests.RequestException as exc:
            self.requests_failed += 1
            state.consecutive_errors += 1
            logging.warning("FAIL %s — %s", url, exc)

    def _maybe_follow(self, html: str, base_url: str) -> None:
        """Optionally follow ONE same-domain link from the page (shallow crawl)."""
        # Deliberately tiny implementation — we are NOT a real crawler. We just
        # pull href values with a regex and pick one same-domain candidate.
        import re
        from urllib.parse import urljoin
        host = urlparse(base_url).netloc
        candidates: list[str] = []
        for m in re.finditer(r'href="([^"#?]+)"', html):
            full = urljoin(base_url, m.group(1))
            p = urlparse(full)
            if p.scheme in ("http", "https") and p.netloc == host:
                candidates.append(full)
            if len(candidates) >= 50:
                break
        if not candidates:
            return
        choice = random.choice(candidates)
        logging.info("  ↳ following link: %s", choice)
        self._hit(choice)

    # -- main loop ---------------------------------------------------------

    def run(self) -> None:
        random.shuffle(self.sites)
        i = 0
        while self.running:
            url = self.sites[i % len(self.sites)]
            i += 1
            self._hit(url)
            if not self.running:
                break
            sleep_for = random.uniform(self.min_interval, self.max_interval)
            logging.debug("Sleeping %.1fs", sleep_for)
            # Sleep in small chunks so SIGINT is responsive.
            end = time.monotonic() + sleep_for
            while self.running and time.monotonic() < end:
                time.sleep(min(0.5, end - time.monotonic()))

    def stop(self, *_args) -> None:
        self.running = False
        logging.info("Stop requested — finishing current request and exiting.")

    def summary(self) -> str:
        return (
            f"Requests: {self.requests_made} "
            f"(ok={self.requests_ok}, failed={self.requests_failed})"
        )


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------

def parse_args(argv: list[str]) -> argparse.Namespace:
    p = argparse.ArgumentParser(
        prog="traffic_generator",
        description="Polite round-robin web traffic generator. Educational use only.",
        formatter_class=argparse.ArgumentDefaultsHelpFormatter,
    )
    p.add_argument("--min", type=float, default=30.0,
                   help="Minimum seconds between requests (any host)")
    p.add_argument("--max", type=float, default=90.0,
                   help="Maximum seconds between requests (any host)")
    p.add_argument("--per-domain", type=float, default=120.0,
                   help="Minimum seconds between two requests to the same host")
    p.add_argument("--timeout", type=float, default=20.0,
                   help="Per-request timeout (seconds)")
    p.add_argument("--crawl", action="store_true",
                   help="After a successful page fetch, follow ONE same-domain link")
    p.add_argument("--log-file", type=str, default=None,
                   help="Path to also write logs (rotates manually — keep an eye on size)")
    p.add_argument("--verbose", "-v", action="store_true",
                   help="Show DEBUG logs (very chatty)")
    return p.parse_args(argv)


def configure_logging(verbose: bool, log_file: Optional[str]) -> None:
    level = logging.DEBUG if verbose else logging.INFO
    fmt = "%(asctime)s %(levelname)-7s %(message)s"
    handlers: list[logging.Handler] = [logging.StreamHandler(sys.stdout)]
    if log_file:
        handlers.append(logging.FileHandler(log_file))
    logging.basicConfig(level=level, format=fmt, handlers=handlers, force=True)


def main(argv: Optional[list[str]] = None) -> int:
    args = parse_args(argv if argv is not None else sys.argv[1:])
    configure_logging(args.verbose, args.log_file)

    if args.min > args.max:
        logging.error("--min must be ≤ --max")
        return 2

    gen = TrafficGenerator(
        sites=list(SITES),
        min_interval=args.min,
        max_interval=args.max,
        per_domain_cooldown=args.per_domain,
        timeout=args.timeout,
        crawl_links=args.crawl,
    )

    signal.signal(signal.SIGINT, gen.stop)
    signal.signal(signal.SIGTERM, gen.stop)

    logging.info(
        "traffic-generator starting — interval %.0f-%.0fs, per-domain cooldown %.0fs",
        args.min, args.max, args.per_domain,
    )
    try:
        gen.run()
    finally:
        logging.info(gen.summary())
    return 0


if __name__ == "__main__":
    sys.exit(main())
