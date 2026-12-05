# Neon Automator 2.0

Creates neon.today accounts in batches: register, sign in, copy the user ID, add the PTP
campaign, sign out, then move on to the next account. A background worker does the work,
so you can close the side panel or switch tabs and it keeps going.

## Install (Chrome / Edge / Brave)
1. Unzip this folder.
2. Open `chrome://extensions` and switch on **Developer mode**.
3. **Keep your old accounts:** if v1 is installed from the same folder path, just replace its
   files and press the **Reload** icon on the extension card. Saved accounts and the next ID
   are migrated automatically. If you remove it or load from a different path, Chrome wipes
   its storage, so press **Copy All Info** in v1 first and use **Import** here afterwards.
4. Otherwise click **Load unpacked** and pick the `neon-automator` folder (the one with `manifest.json`).
5. Pin the extension and click its icon. The side panel opens.

## Use
- **Run tab**: set the next account number and how many accounts to create, press *Create accounts*.
  The card at the top shows the step tracker, batch progress and a Pause / Stop control.
  A small badge on the neon.today page shows the same status and has its own Stop button.
- **Accounts tab**: every account is saved the moment its ID is captured (marked *No PTP* until
  the campaign is added). Search, copy Info / Email / ID, delete one, copy all, export
  TXT / CSV / JSON, or import a JSON export or lines like `gerbon12, <id>`.
- **Settings tab**: password, email template (`gerbonscott{n}@gmail.com`), saved-info format
  (`gerbon{n}, {id}`), PTP URL, country / device options, captcha characters, speed, timeouts.
  Everything saves automatically.
- **Log tab**: a persistent activity log of what happened and why.

## What it does when things go wrong
- **Sign-up rejected** (e.g. captcha): retries with a different captcha character, up to the
  limit in Settings. If the email is already registered it skips to the next number (or stops, your choice).
- **Stale session** from an earlier run: signs out first, then registers.
- **A step makes no progress** for the timeout: the page is reloaded and the step retried
  (3 times), then the run stops with *Needs attention* and a desktop notification.
  Use **Retry step** or **Skip account**.
- **PTP can't be added** after 3 tries: the account is kept (marked *No PTP*), it signs out and carries on.
- **Tab closed** or browser restarted: the run pauses; press Resume.

## Notes
- Only the tab the run started in is controlled. Other neon.today tabs are left alone.
- Works with the page structure the v1 extension used. If neon.today changes its form
  field names, the selectors are at the top of each step in `content.js`.
