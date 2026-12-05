#!/usr/bin/env python3
"""
NEON Rotator CLI — Concurrent Multi-ID Edition (app.py)
No GUI, no Android APK. Pure Python automation that replicates
the original neon-andrusha015.apk surfing flow across ALL IDs at once.

Each ID runs in its own thread with its own session (cookies never mix).
Dashboard shows live stats for every ID simultaneously.

Usage:
    python app.py          # reads INFO.txt by default
    python app.py myfile.txt  # reads a custom file

Requires:
    pip install requests pycryptodome
"""

import json
import sys
import time
import base64
import os
import shutil
import re
import threading
from threading import Lock
import random
from pathlib import Path

import requests
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry
from Crypto.Cipher import AES
from Crypto.Util.Padding import unpad

# ---------------------------------------------------------------------------
# Configuration (confirmed from decompiling neon-andrusha015.apk)
# ---------------------------------------------------------------------------
BASE = "https://neon.today/andrusha/"
UA = "Mozilla/5.0 (Linux; Android 10; K) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/123.0.0.0 Mobile Safari/537.36"
KEY = "kIjrn5yhNhsbwhdgryuHnrhGbto9Ujw2"   # 32 chars
IV = KEY[:16].encode("utf-8")                # first 16 chars as IV

NO_ADS_BEFORE_SWITCH = 2      # consecutive "no ad" answers before switching ID
NO_ADS_WAIT_SECONDS = 30      # original app waits 30s between "no ad" retries
ALL_IDLE_WAIT_SECONDS = 300   # every ID gave no ads -> pause 5 min
CONNECT_TIMEOUT = 20          # seconds
READ_TIMEOUT = 30             # seconds
MAX_RETRIES = 3               # retry failed HTTP calls
UI_REFRESH = 0.5              # seconds between dashboard redraws
REQUEST_JITTER = 1.0          # random seconds added between requests per ID

ANSI_RE = re.compile(r"\x1b\[[0-9;?]*[A-Za-z]")

# ---------------------------------------------------------------------------
# Terminal / UI helpers
# ---------------------------------------------------------------------------
def get_terminal_size():
    try:
        size = shutil.get_terminal_size((80, 24))
        return size.columns, size.lines
    except Exception:
        return 80, 24


COLORS = {
    "reset": "\x1b[0m",
    "bold": "\x1b[1m",
    "dim": "\x1b[2m",
    "red": "\x1b[31m",
    "green": "\x1b[32m",
    "yellow": "\x1b[33m",
    "blue": "\x1b[34m",
    "magenta": "\x1b[35m",
    "cyan": "\x1b[36m",
    "white": "\x1b[37m",
    "hide_cursor": "\x1b[?25l",
    "show_cursor": "\x1b[?25h",
    "clear": "\x1b[2J",
    "home": "\x1b[H",
}

USE_COLOR = sys.stdout.isatty() and os.environ.get("NO_COLOR") is None


def c(code, text):
    if not USE_COLOR:
        return text
    return COLORS[code] + text + COLORS["reset"]


def visible_len(text):
    return len(ANSI_RE.sub("", str(text)))


def fit(text, width):
    text = str(text)
    vlen = visible_len(text)
    if vlen > width:
        return text[:width - 1] + "…"
    return text + " " * (width - vlen)


# ---------------------------------------------------------------------------
# Shared statistics (thread-safe)
# ---------------------------------------------------------------------------
class IDStats:
    def __init__(self, alias, aid):
        self.alias = alias
        self.aid = aid
        self.watched = 0
        self.verified = 0
        self.failed = 0
        self.no_ads = 0
        self.last_ad = "—"
        self.current_ad_id = None
        self.current_ad_duration = 0
        self.current_ad_remaining = 0
        self.current_ad_start = 0
        self.status = "idle"  # idle, logging_in, watching, verifying, no_ads, error
        self.last_log = ""
        self.lock = Lock()

    def verified_rate(self):
        if self.watched == 0:
            return 0.0
        return (self.verified / self.watched) * 100


class GlobalStats:
    def __init__(self, ids):
        self.id_stats = {i: IDStats(alias, aid) for i, (alias, aid) in enumerate(ids)}
        self.total_ads = 0
        self.total_verified = 0
        self.total_failed = 0
        self.total_no_ads = 0
        self.rotations = 0
        self.total_watch_seconds = 0
        self.start_time = time.time()
        self.logs = []
        self.lock = Lock()
        self.running = True

    def log(self, kind, text):
        with self.lock:
            self.logs.append((kind, str(text)))
            if len(self.logs) > 60:
                self.logs = self.logs[-60:]

    def uptime(self):
        return int(time.time() - self.start_time)

    def verified_rate(self):
        if self.total_ads == 0:
            return 0.0
        return (self.total_verified / self.total_ads) * 100


# ---------------------------------------------------------------------------
# Session helper
# ---------------------------------------------------------------------------
def make_session() -> requests.Session:
    s = requests.Session()
    retry = Retry(
        total=MAX_RETRIES,
        backoff_factor=2,
        status_forcelist=[429, 500, 502, 503, 504],
        allowed_methods=["GET"],
    )
    adapter = HTTPAdapter(max_retries=retry)
    s.mount("https://", adapter)
    s.mount("http://", adapter)

    s.headers.update({
        "User-Agent": UA,
        "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,image/avif,image/webp,*/*;q=0.8",
        "Accept-Language": "en-US,en;q=0.9",
        "Accept-Encoding": "gzip, deflate, br",
        "Connection": "keep-alive",
        "Upgrade-Insecure-Requests": "1",
        "Sec-Fetch-Dest": "document",
        "Sec-Fetch-Mode": "navigate",
        "Sec-Fetch-Site": "none",
        "Sec-Fetch-User": "?1",
    })
    return s


# ---------------------------------------------------------------------------
# AES decryption
# ---------------------------------------------------------------------------
def aes_decrypt(b64_token: str) -> str:
    raw = base64.b64decode(b64_token)
    cipher = AES.new(KEY.encode("utf-8"), AES.MODE_CBC, IV)
    decrypted = cipher.decrypt(raw)
    return unpad(decrypted, AES.block_size).decode("utf-8")


# ---------------------------------------------------------------------------
# ID file parsing
# ---------------------------------------------------------------------------
def read_ids(path: str):
    ids = []
    with open(path, "r", encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line or line.startswith("#") or "," not in line:
                continue
            parts = [p.strip() for p in line.split(",")]
            alias = parts[0]
            aid = parts[-1]
            ids.append((alias, aid))
    return ids


# ---------------------------------------------------------------------------
# Per-ID worker thread
# ---------------------------------------------------------------------------
def id_worker(index: int, alias: str, aid: str, stats: GlobalStats):
    """Runs the complete surfing loop for a single ID in its own thread."""
    while stats.running:
        with id_stats_lock(index):
            stats.id_stats[index].status = "logging_in"
            stats.id_stats[index].no_ads = 0

        session = make_session()

        # Warmup
        try:
            session.get(BASE, timeout=(CONNECT_TIMEOUT, READ_TIMEOUT))
        except requests.RequestException:
            pass

        # Login
        login_ok = False
        try:
            r = session.get(BASE + f"login/{aid}", headers={"User-Agent": ""},
                            timeout=(CONNECT_TIMEOUT, READ_TIMEOUT))
            body = r.text.strip()
            login_ok = (body == "200")
            with id_stats_lock(index):
                stats.id_stats[index].last_log = f"[login] status={r.status_code} body='{body}'"
                stats.log("info", f"{alias[:8]}: login {body}")
        except requests.RequestException as e:
            with id_stats_lock(index):
                stats.id_stats[index].status = "error"
                stats.id_stats[index].last_log = f"[login] error: {e}"
                stats.log("fail", f"{alias[:8]}: login error {e}")
            time.sleep(10)
            continue

        if not login_ok:
            with id_stats_lock(index):
                stats.id_stats[index].status = "error"
                stats.id_stats[index].no_ads += 1
            time.sleep(10)
            continue

        # Login succeeded
        with id_stats_lock(index):
            stats.id_stats[index].status = "watching"
            stats.id_stats[index].no_ads = 0

        no_ads_count = 0

        while stats.running:
            # Get ad
            ad = None
            try:
                r = session.get(BASE + f"get/{aid}",
                                timeout=(CONNECT_TIMEOUT, READ_TIMEOUT))
                text = r.text.strip()
                with id_stats_lock(index):
                    stats.id_stats[index].last_log = f"[get] status={r.status_code} body='{text[:100]}'"
                    stats.log("debug", f"{alias[:8]}: get status={r.status_code} body='{text[:100]}'")
                if text:
                    try:
                        data = json.loads(text)
                        ad = (int(data["Id"]), int(data["Duration"]))
                    except Exception:
                        pass
            except requests.RequestException as e:
                with id_stats_lock(index):
                    stats.id_stats[index].last_log = f"[get] error: {e}"
                    stats.log("fail", f"{alias[:8]}: get error {e}")
                time.sleep(5)
                continue

            if ad is None:
                no_ads_count += 1
                with id_stats_lock(index):
                    stats.id_stats[index].no_ads = no_ads_count
                    stats.id_stats[index].status = "no_ads"
                    stats.id_stats[index].last_log = f"No ads ({no_ads_count}/{NO_ADS_BEFORE_SWITCH})"
                    stats.log("warn", f"{alias[:8]}: no ads ({no_ads_count}/{NO_ADS_BEFORE_SWITCH})")
                    stats.total_no_ads += 1

                if no_ads_count >= NO_ADS_BEFORE_SWITCH:
                    with id_stats_lock(index):
                        stats.id_stats[index].status = "idle"
                        stats.rotations += 1
                    stats.log("warn", f"{alias[:8]}: switching after {NO_ADS_BEFORE_SWITCH} no-ads")
                    break  # exit inner loop, re-login fresh

                time.sleep(NO_ADS_WAIT_SECONDS)
                continue

            no_ads_count = 0
            ad_id, duration = ad

            with id_stats_lock(index):
                stats.id_stats[index].current_ad_id = ad_id
                stats.id_stats[index].current_ad_duration = duration
                stats.id_stats[index].current_ad_remaining = duration
                stats.id_stats[index].current_ad_start = time.time()
                stats.id_stats[index].last_ad = str(ad_id)
                stats.id_stats[index].status = "watching"
                stats.id_stats[index].last_log = f"Ad {ad_id} — watching {duration}s"
                stats.log("info", f"{alias[:8]}: ad {ad_id} watching {duration}s")

            # Show ad
            try:
                cookies = "; ".join(f"{c.name}={c.value}" for c in session.cookies)
                headers = {
                    "User-Agent": UA,
                    "Cookie": cookies,
                    "Referer": BASE,
                }
                session.get(BASE + f"out/{ad_id}", headers=headers, allow_redirects=True,
                            timeout=(CONNECT_TIMEOUT, READ_TIMEOUT))
            except requests.RequestException as e:
                with id_stats_lock(index):
                    stats.id_stats[index].last_log = f"[out] error: {e}"

            # Wait for duration (watch the ad)
            end_time = time.time() + duration
            while stats.running and time.time() < end_time:
                remaining = int(end_time - time.time())
                with id_stats_lock(index):
                    stats.id_stats[index].current_ad_remaining = remaining
                time.sleep(0.5)

            # Report & verify
            ok = False
            try:
                r = session.get(BASE + f"iwatched2/{ad_id}", headers={"User-Agent": UA},
                                timeout=(CONNECT_TIMEOUT, READ_TIMEOUT))
                token = r.text.strip()
                decrypted = aes_decrypt(token)
                r2 = session.get(BASE + f"check/{decrypted}", headers={"User-Agent": UA},
                                 timeout=(CONNECT_TIMEOUT, READ_TIMEOUT))
                ok = r2.text.strip() == "ok"
                with id_stats_lock(index):
                    stats.id_stats[index].last_log = f"[check] body='{r2.text.strip()}'"
                    stats.log("info" if ok else "fail",
                              f"{alias[:8]}: verify {ad_id} -> {'ok' if ok else r2.text.strip()}")
            except Exception as e:
                with id_stats_lock(index):
                    stats.id_stats[index].last_log = f"[verify] error: {e}"
                    stats.log("fail", f"{alias[:8]}: verify error {e}")

            # Update stats
            with id_stats_lock(index):
                stats.id_stats[index].watched += 1
                stats.id_stats[index].current_ad_id = None
                stats.id_stats[index].current_ad_remaining = 0
                stats.id_stats[index].current_ad_start = 0
                stats.id_stats[index].status = "watching"

                if ok:
                    stats.id_stats[index].verified += 1
                    stats.id_stats[index].status = "watching"
                    stats.total_verified += 1
                else:
                    stats.id_stats[index].failed += 1
                    stats.id_stats[index].status = "error"

                stats.total_ads += 1
                stats.total_watch_seconds += duration

            # Small jitter before next ad
            time.sleep(random.uniform(0.5, REQUEST_JITTER))


# Thread lock per ID index (to protect id_stats access)
_id_locks = {}


def id_stats_lock(index):
    if index not in _id_locks:
        _id_locks[index] = Lock()
    return _id_locks[index]


# ---------------------------------------------------------------------------
# Dashboard rendering
# ---------------------------------------------------------------------------
def render_dashboard(stats: GlobalStats, ids):
    W, H = get_terminal_size()
    W = max(40, min(W, 100))

    now = time.time()
    uptime = stats.uptime()
    up_h = uptime // 3600
    up_m = (uptime % 3600) // 60
    up_s = uptime % 60

    lines = []

    # ── Header ──
    lines.append(c("bold", c("cyan", "╔══ NEON Rotator CLI (Live) ══╗")))
    lines.append(c("bold", f"║ Status: {c('green', 'SURFING'):<10}  IDs: {len(ids)}  Uptime: {up_h:02d}:{up_m:02d}:{up_s:02d} ║"))
    lines.append(c("bold", c("cyan", "╠════════════════════════════════════╣")))

    # ── Global stats ──
    lines.append(f"║ {c('white', 'Watched:')} {c('green', str(stats.total_ads)):>4}  "
                 f"{c('white', 'Verified:')} {c('green', str(stats.total_verified)):>4}  "
                 f"{c('white', 'Failed:')} {c('red', str(stats.total_failed)):>3}  "
                 f"{c('white', 'Rate:')} {c('yellow', f'{stats.verified_rate():.0f}%')}")
    lines.append(f"║ {c('white', 'Rotations:')} {c('magenta', str(stats.rotations)):>3}  "
                 f"{c('white', 'Watch:')} {c('blue', f'{stats.total_watch_seconds}s'):>5}  "
                 f"{c('white', 'No-ads:')} {c('yellow', str(stats.total_no_ads)):>4} ║")
    lines.append(c("bold", c("cyan", "╠════════════════════════════════════╣")))

    # ── Per-ID table ──
    lines.append(f"║ {c('bold', 'ID Table')}")
    for i, (alias, aid) in enumerate(ids):
        d = stats.id_stats[i]
        mark = "●" if d.status in ("watching", "verifying") else "○"
        timer = "—"
        if d.current_ad_remaining > 0 and d.current_ad_start > 0:
            elapsed = int(now - d.current_ad_start)
            timer = f"{max(0, d.current_ad_duration - elapsed)}s"
        v_rate = d.verified_rate()
        rate_color = "green" if v_rate >= 80 else "yellow" if v_rate > 0 else "red"
        line = (f"║ {mark} {fit(f'{i+1}. {alias}', 12)} "
                f"[{fit(str(d.current_ad_id or '—'), 8)}] "
                f"{fit(timer, 6)} "
                f"w{d.watched} v{d.verified} f{d.failed} "
                f"{c(rate_color, f'{v_rate:.0f}%')} "
                f"{d.status}")
        lines.append(fit(line, W - 1) + "║")
    lines.append(c("bold", c("cyan", "╠════════════════════════════════════╣")))

    # ── Recent activity ──
    lines.append(f"║ {c('bold', 'Recent Activity')}")
    recent = stats.logs[-8:] if len(stats.logs) > 8 else stats.logs
    for kind, text in recent:
        icon = {"ok": "+", "fail": "-", "info": "*", "warn": "!", "debug": "."}.get(kind, "*")
        color = {"ok": "green", "fail": "red", "info": "white", "warn": "yellow", "debug": "dim"}.get(kind, "white")
        short_text = fit(text, W - 8)
        lines.append(f"║  {c(color, icon)} {short_text}║")

    # ── Footer ──
    lines.append(c("bold", c("cyan", "╚════════════════════════════════════╝")))
    lines.append(c("white", "Press Ctrl+C to stop  |  All IDs running concurrently"))

    return "\n".join(lines)


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------
def main(ids_file: str = "INFO.txt"):
    ids = read_ids(ids_file)
    if not ids:
        print("No IDs found in", ids_file)
        sys.exit(1)

    stats = GlobalStats(ids)

    # Clear screen + hide cursor
    sys.stdout.write(COLORS["clear"] + COLORS["hide_cursor"])
    sys.stdout.flush()

    threads = []
    try:
        # Start one worker thread per ID
        for i, (alias, aid) in enumerate(ids):
            t = threading.Thread(target=id_worker, args=(i, alias, aid, stats),
                                 daemon=True, name=f"ID-{i}")
            t.start()
            threads.append(t)
            time.sleep(0.3)  # small stagger to avoid hammering login at once

        # Main loop: render dashboard
        while stats.running:
            sys.stdout.write(COLORS["home"] + render_dashboard(stats, ids))
            sys.stdout.flush()
            time.sleep(UI_REFRESH)

    except KeyboardInterrupt:
        pass
    finally:
        stats.running = False
        for t in threads:
            t.join(timeout=5)
        sys.stdout.write(COLORS["show_cursor"] + COLORS["reset"] + "\n")
        sys.stdout.flush()
        print("\nSession ended.")
        print(f"Ads watched: {stats.total_ads} | Verified: {stats.total_verified} | Failed: {stats.total_failed}")
        print(f"Rotations: {stats.rotations} | Uptime: {stats.uptime()}s")


if __name__ == "__main__":
    target = sys.argv[1] if len(sys.argv) > 1 else "INFO.txt"
    main(target)
