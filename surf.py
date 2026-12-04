#!/usr/bin/env python3
"""
NEON Rotator CLI — Termux / Android friendly.
No GUI, no Android APK. Pure Python automation that replicates
the original neon-andrusha015.apk surfing flow.

Usage:
    python surf.py          # reads ids.txt by default
    python surf.py myfile.txt  # reads a custom file

Requires:
    pip install requests pycryptodome
"""

import json
import sys
import time
import base64
import os
import shutil
from pathlib import Path
from threading import Lock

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


# ---------------------------------------------------------------------------
# Terminal / UI helpers (works on Termux & regular terminals)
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
    "bg_red": "\x1b[41m",
    "bg_green": "\x1b[42m",
    "bg_yellow": "\x1b[43m",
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


def fit(text, width):
    """Truncate/pad text to exact width (no ANSI inside)."""
    text = str(text)
    if len(text) > width:
        return text[:width - 1] + "…"
    return text + " " * (width - len(text))


# ---------------------------------------------------------------------------
# Session state / statistics
# ---------------------------------------------------------------------------
class Stats:
    def __init__(self, ids):
        self.ids = ids                      # list of (alias, aid)
        self.id_data = {i: {"watched": 0, "verified": 0, "failed": 0, "last": "—", "status": "idle"}
                        for i in range(len(ids))}
        self.total_ads = 0
        self.total_verified = 0
        self.total_failed = 0
        self.total_no_ads = 0
        self.rotations = 0
        self.total_watch_seconds = 0
        self.start_time = time.time()
        self.current_ad_id = None
        self.current_ad_duration = 0
        self.current_ad_remaining = 0
        self.current_ad_start = 0
        self.current_index = 0
        self.logs = []                      # list of (kind, text)
        self.lock = Lock()

    def log(self, kind, text):
        with self.lock:
            self.logs.append((kind, text))
            if len(self.logs) > 60:
                self.logs = self.logs[-60:]

    def uptime(self):
        return int(time.time() - self.start_time)

    def verified_rate(self):
        if self.total_ads == 0:
            return 0.0
        return (self.total_verified / self.total_ads) * 100


# ---------------------------------------------------------------------------
# Session with automatic retry on connection drops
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
# AES decryption (matches AES256.kt in the original APK)
# AES/CBC/PKCS5Padding, key = 32 chars, IV = first 16 chars of key, Base64 input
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
    """Read Alias,ID from a text file (one per line).
    Lines starting with # are treated as comments and skipped.
    """
    ids = []
    with open(path, "r", encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line or line.startswith("#") or "," not in line:
                continue
            parts = [p.strip() for p in line.split(",")]
            alias = parts[0]
            aid = parts[-1]  # last field is the ID
            ids.append((alias, aid))
    return ids


# ---------------------------------------------------------------------------
# API steps (mirror the original app exactly)
# ---------------------------------------------------------------------------
def login(session: requests.Session, aid: str, stats: Stats) -> bool:
    """GET login/<id> -> body "200" means valid. Original sends NO User-Agent here."""
    try:
        r = session.get(BASE + f"login/{aid}", headers={"User-Agent": ""},
                        timeout=(CONNECT_TIMEOUT, READ_TIMEOUT))
        body = r.text.strip()
        stats.log("info", f"[login] {aid[:8]}… status={r.status_code} body='{body}'")
        return body == "200"
    except requests.RequestException as e:
        stats.log("fail", f"[login] request error: {e}")
        return False


def warmup_session(session: requests.Session, stats: Stats) -> None:
    """Optional warmup: hit the base URL to establish cookies/session."""
    try:
        r = session.get(BASE, timeout=(CONNECT_TIMEOUT, READ_TIMEOUT))
        stats.log("info", f"[warmup] status={r.status_code} cookies={len(session.cookies)}")
    except requests.RequestException as e:
        stats.log("warn", f"[warmup] error: {e}")


def get_ad(session: requests.Session, aid: str, stats: Stats):
    """GET get/<id> -> JSON {"Id":int,"Duration":int}. Empty/non-JSON = no ads."""
    cookie_str = "; ".join(f"{c.name}={c.value}" for c in session.cookies)
    stats.log("debug", f"[get] cookies={cookie_str[:80]}")
    try:
        r = session.get(BASE + f"get/{aid}",
                        timeout=(CONNECT_TIMEOUT, READ_TIMEOUT))
    except requests.RequestException as e:
        stats.log("fail", f"[get] request error: {e}")
        return None
    text = r.text.strip()
    stats.log("info", f"[get] status={r.status_code} body='{text[:120]}' cookies={len(session.cookies)}")
    if not text:
        return None
    try:
        data = json.loads(text)
        return int(data["Id"]), int(data["Duration"])
    except Exception:
        return None


def show_ad(session: requests.Session, ad_id: int, stats: Stats):
    """WebView loads out/<adId> with header Cookie: built from session cookie store."""
    cookies = "; ".join(f"{c.name}={c.value}" for c in session.cookies)
    headers = {
        "User-Agent": UA,
        "Cookie": cookies,
        "Referer": BASE,
    }
    try:
        session.get(BASE + f"out/{ad_id}", headers=headers, allow_redirects=True,
                    timeout=(CONNECT_TIMEOUT, READ_TIMEOUT))
        stats.log("info", f"[out] ad={ad_id} cookies={len(session.cookies)}")
    except requests.RequestException as e:
        stats.log("fail", f"[out] request error: {e}")


def report_and_verify(session: requests.Session, ad_id: int, duration: int, stats: Stats) -> bool:
    """After Duration seconds: iwatched2 -> decrypt -> check."""
    time.sleep(duration)  # original uses CountDownTimer for Duration seconds
    try:
        r = session.get(BASE + f"iwatched2/{ad_id}", headers={"User-Agent": UA},
                        timeout=(CONNECT_TIMEOUT, READ_TIMEOUT))
    except requests.RequestException as e:
        stats.log("fail", f"[iwatched2] request error: {e}")
        return False
    token = r.text.strip()
    stats.log("debug", f"[iwatched2] token='{token[:80]}…'")
    try:
        decrypted = aes_decrypt(token)
    except Exception as e:
        stats.log("fail", f"[AES] decrypt error: {e}")
        return False
    stats.log("debug", f"[check] decrypted='{decrypted[:80]}'")
    try:
        r2 = session.get(BASE + f"check/{decrypted}", headers={"User-Agent": UA},
                         timeout=(CONNECT_TIMEOUT, READ_TIMEOUT))
        ok = r2.text.strip() == "ok"
        stats.log("info", f"[check] status={r2.status_code} body='{r2.text.strip()}'")
        return ok
    except requests.RequestException as e:
        stats.log("fail", f"[check] request error: {e}")
        return False


# ---------------------------------------------------------------------------
# Dashboard rendering
# ---------------------------------------------------------------------------
def render_dashboard(stats: Stats, ids):
    W, H = get_terminal_size()
    W = max(40, min(W, 100))

    now = time.time()
    uptime = stats.uptime()
    up_h = uptime // 3600
    up_m = (uptime % 3600) // 60
    up_s = uptime % 60

    idx = stats.current_index
    alias, aid = ids[idx]
    id_info = stats.id_data[idx]

    # Current ad timer
    timer_text = "—"
    if stats.current_ad_remaining > 0 and stats.current_ad_start > 0:
        elapsed = int(now - stats.current_ad_start)
        remaining = max(0, stats.current_ad_duration - elapsed)
        timer_text = f"{remaining}s"

    lines = []

    # ── Header ──
    lines.append(c("bold", c("cyan", "╔══ NEON Rotator CLI ══╗")))
    lines.append(c("bold", f"║ Status: {c('green', 'SURFING'):<20} ║"))
    lines.append(c("bold", f"║ ID: {fit(f'{alias} ({aid[:8]}…)', W-10)}║"))
    lines.append(c("bold", c("cyan", "╠═══════════════════════╣")))

    # ── Session stats ──
    lines.append(f"║ {c('white', 'Ads watched:')} {c('green', str(stats.total_ads)):>4}  "
                 f"{c('white', 'Verified:')} {c('green', str(stats.total_verified)):>4}  "
                 f"{c('white', 'Failed:')} {c('red', str(stats.total_failed)):>3} ║")
    lines.append(f"║ {c('white', 'Rate:')} {c('yellow', f'{stats.verified_rate():.0f}%'):>6}  "
                 f"{c('white', 'Rotations:')} {c('magenta', str(stats.rotations)):>3}  "
                 f"{c('white', 'Watch:')} {c('blue', f'{stats.total_watch_seconds}s'):>5} ║")
    lines.append(f"║ {c('white', 'No-ads:')} {c('yellow', str(stats.total_no_ads)):>4}  "
                 f"{c('white', 'Uptime:')} {c('blue', f'{up_h:02d}:{up_m:02d}:{up_s:02d}'):>8} ║")
    lines.append(c("bold", c("cyan", "╠═══════════════════════╣")))

    # ── Current ad ──
    lines.append(f"║ {c('white', 'Ad ID:')} {c('white', str(stats.current_ad_id or '—')):>8}  "
                 f"{c('white', 'Timer:')} {c('cyan', timer_text):>5} ║")
    lines.append(c("bold", c("cyan", "╠═══════════════════════╣")))

    # ── Per-ID table ──
    lines.append(f"║ {c('bold', 'ID Table')}")
    for i, (a, aid_val) in enumerate(ids):
        d = stats.id_data[i]
        mark = "●" if i == idx else " "
        v_rate = (d["verified"] / d["watched"] * 100) if d["watched"] > 0 else 0
        line = (f"║ {mark} {i+1}. {fit(a, 10)} "
                f"w{d['watched']} v{d['verified']} f{d['failed']} "
                f"{c('green' if v_rate >= 80 else 'yellow' if v_rate > 0 else 'red', f'{v_rate:.0f}%')}")
        lines.append(fit(line, W - 1) + "║")
    lines.append(c("bold", c("cyan", "╠═══════════════════════╣")))

    # ── Recent activity ──
    lines.append(f"║ {c('bold', 'Recent Activity')}")
    recent = stats.logs[-8:] if len(stats.logs) > 8 else stats.logs
    for kind, text in recent:
        icon = {"ok": "+", "fail": "-", "info": "*", "warn": "!", "debug": "."}.get(kind, "*")
        color = {"ok": "green", "fail": "red", "info": "white", "warn": "yellow", "debug": "dim"}.get(kind, "white")
        short_text = fit(text, W - 8)
        lines.append(f"║  {c(color, icon)} {short_text}║")

    # ── Footer ──
    lines.append(c("bold", c("cyan", "╚═══════════════════════╝")))
    lines.append(c("white", "Press Ctrl+C to stop  |  ids.txt: " + c("yellow", "loaded")))

    return "\n".join(lines)


# ---------------------------------------------------------------------------
# Main loop
# ---------------------------------------------------------------------------
def main(ids_file: str = "ids.txt"):
    ids = read_ids(ids_file)
    if not ids:
        print("No IDs found in", ids_file)
        sys.exit(1)

    stats = Stats(ids)

    # Clear screen + hide cursor for dashboard
    sys.stdout.write(COLORS["clear"] + COLORS["hide_cursor"])
    sys.stdout.flush()

    try:
        while True:
            alias, aid = ids[idx := stats.current_index]
            print(f"\n=== ID [{idx + 1}/{len(ids)}] {alias} ({aid}) ===")

            # Fresh session per ID so cookies/sessions never mix (matches clearSessions())
            session = make_session()

            # Warm up session with a base request (may set cookies)
            warmup_session(session, stats)

            if not login(session, aid, stats):
                print("Login failed — skipping ID")
                stats.current_index = (stats.current_index + 1) % len(ids)
                stats.total_no_ads += 1
                if stats.total_no_ads % len(ids) == 0:
                    print(f"All IDs idle — waiting {ALL_IDLE_WAIT_SECONDS}s, then rotating again")
                    time.sleep(ALL_IDLE_WAIT_SECONDS)
                continue

            stats.total_no_ads = 0
            no_ads = 0

            while True:
                # Redraw dashboard before each get_ad call
                sys.stdout.write(COLORS["home"] + render_dashboard(stats, ids))
                sys.stdout.flush()

                ad = get_ad(session, aid, stats)
                if ad is None:
                    no_ads += 1
                    print(f"No ads ({no_ads}/{NO_ADS_BEFORE_SWITCH}) — waiting {NO_ADS_WAIT_SECONDS}s")
                    stats.log("warn", f"No ads ({no_ads}/{NO_ADS_BEFORE_SWITCH}) for {aid[:8]}…")
                    if no_ads >= NO_ADS_BEFORE_SWITCH:
                        print("Switching to next ID")
                        stats.rotations += 1
                        break
                    time.sleep(NO_ADS_WAIT_SECONDS)
                    continue

                no_ads = 0
                ad_id, duration = ad
                stats.current_ad_id = ad_id
                stats.current_ad_duration = duration
                stats.current_ad_remaining = duration
                stats.current_ad_start = time.time()

                print(f"Ad {ad_id} — watching {duration}s…")
                stats.log("info", f"Ad {ad_id} — watching {duration}s")

                show_ad(session, ad_id, stats)
                ok = report_and_verify(session, ad_id, duration, stats)

                # Update stats
                stats.id_data[idx]["watched"] += 1
                stats.id_data[idx]["last"] = str(ad_id)
                stats.total_ads += 1
                stats.total_watch_seconds += duration

                if ok:
                    stats.id_data[idx]["verified"] += 1
                    stats.id_data[idx]["status"] = "ok"
                    stats.total_verified += 1
                    print(f"View verified: OK")
                    stats.log("ok", f"View verified OK (ad {ad_id})")
                else:
                    stats.id_data[idx]["failed"] += 1
                    stats.id_data[idx]["status"] = "failed"
                    stats.total_failed += 1
                    print(f"View verified: FAILED")
                    stats.log("fail", f"View verified FAILED (ad {ad_id})")

                stats.current_ad_remaining = 0
                stats.current_ad_id = None

                # Redraw dashboard after verification
                sys.stdout.write(COLORS["home"] + render_dashboard(stats, ids))
                sys.stdout.flush()

            stats.current_index = (stats.current_index + 1) % len(ids)

    except KeyboardInterrupt:
        pass
    finally:
        sys.stdout.write(COLORS["show_cursor"] + COLORS["reset"] + "\n")
        sys.stdout.flush()
        print("\nSession ended.")
        print(f"Ads watched: {stats.total_ads} | Verified: {stats.total_verified} | Failed: {stats.total_failed}")
        print(f"Rotations: {stats.rotations} | Uptime: {stats.uptime()}s")


if __name__ == "__main__":
    target = sys.argv[1] if len(sys.argv) > 1 else "ids.txt"
    main(target)
