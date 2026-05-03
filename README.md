# web-traffic-generator

A small Python script that produces a steady, polite stream of web traffic by
round-robining across ten popular, public, non-controversial sites. Built for
homelab and learning use — exercising a proxy, DNS resolver, network monitor,
or just generating background noise on a link you own.

## What it actually does

- Picks one URL at a time from a curated list of ten sites (Wikipedia, GitHub,
  Stack Overflow, MDN, Hacker News, Python.org, BBC, Guardian, NASA, Reddit's
  public JSON API).
- Issues a single GET. No forms, no logins, no posting.
- Sleeps a randomised interval (default 30–90s) before the next request.
- Enforces a per-domain cooldown (default 120s) so no single host gets hit
  rapidly.
- Reads and respects each domain's `robots.txt`.
- Honours `429` / `503` and `Retry-After` headers — backs off the offending host.
- Rotates a small pool of real desktop User-Agents and **always identifies
  itself honestly** with a `traffic-generator/1.0` suffix.
- Optional shallow crawl: with `--crawl`, follows ONE same-domain link per
  page after a successful fetch.

## What it is not

- Not a load tester, scraper, click-fraud tool, or DDoS aid.
- Not stealthy — every request carries an honest UA suffix.
- Not for sites you do not own permission to send traffic to in volume. The
  defaults are deliberately gentle so the tool stays well within polite-bot
  territory; do not crank the intervals to zero.

## Install

```bash
git clone https://github.com/michealgarner/web-traffic-generator.git
cd web-traffic-generator
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
```

## Run

Basic:

```bash
python3 traffic_generator.py
```

With shallow link-following and verbose logs:

```bash
python3 traffic_generator.py --crawl -v
```

Custom intervals (mean roughly one request per minute, never two requests
to the same host within five minutes):

```bash
python3 traffic_generator.py --min 45 --max 75 --per-domain 300
```

All options:

```text
--min N            Minimum seconds between requests (default 30)
--max N            Maximum seconds between requests (default 90)
--per-domain N     Minimum seconds between requests to the same host (default 120)
--timeout N        Per-request timeout (default 20)
--crawl            Follow ONE same-domain link per page
--log-file PATH    Mirror logs to a file (in addition to stdout)
--verbose, -v      Show DEBUG logs
```

Stop with `Ctrl-C`. The current request finishes, then the script prints a
summary and exits.

## Run under tmux (recommended for unattended use)

`tmux` lets the script keep running after you close your terminal.

```bash
# Create a new named session and start the script in one go
tmux new -s traffic 'source .venv/bin/activate && python3 traffic_generator.py --log-file traffic.log'

# Detach from the session (script keeps running): press Ctrl-b then d

# Reattach later from any shell
tmux attach -t traffic

# List sessions
tmux ls

# Stop the script cleanly: reattach, then Ctrl-C, then exit the shell
```

## Logs

By default, logs go to stdout in this format:

```text
2026-05-03 09:14:22,103 INFO    200 https://en.wikipedia.org/wiki/Special:Random — 84211 bytes in 312ms
2026-05-03 09:15:08,442 INFO    200 https://news.ycombinator.com/ — 11820 bytes in 91ms
```

Add `--log-file traffic.log` to also persist to disk. The bodies are never
logged.

## Editing the site list

Open `traffic_generator.py` and edit `SITES`. If you add a site, keep the
list non-controversial and pick high-traffic targets that won't notice
polite background access.

## Licence

MIT — see `LICENSE`.
