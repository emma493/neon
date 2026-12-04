# NEON Rotator CLI

No GUI, no Android, no APK. Pure Python command-line automation that replicates
the original `neon-andrusha015.apk` surfing flow.

## Files

- `surf.py` — the automation script
- `ids.txt` — your ID list (one `Alias,ID` per line)
- `README.md` — this file

## Setup

```cmd
pip install requests pycryptodome
```

## Run

```cmd
python surf.py ids.txt
```

## How it works

1. **Login** — `GET login/<id>` (no User-Agent, matches original)
2. **Get ad** — `GET get/<id>` → parses `{"Id":int,"Duration":int}`
3. **Show ad** — `GET out/<adId>` with `Cookie:` header + mobile UA
4. **Timer** — waits `Duration` seconds
5. **Report** — `GET iwatched2/<adId>` → Base64 AES token
6. **Verify** — decrypts token → `GET check/<decrypted>` → expects `"ok"`
7. **Rotate** — after 2 consecutive no-ads, switches to next ID; wraps to #1

Press `Ctrl+C` to stop.
