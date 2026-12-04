import requests
import getpass
import time
import base64
import os
import shutil
import re
from bs4 import BeautifulSoup
from decimal import Decimal, InvalidOperation, ROUND_DOWN
from urllib.parse import urljoin, urlsplit
from threading import Lock


# ============================================================
# NEON CREDIT MANAGER - CONTINUOUS LIVE SESSION (with Dashboard UI)
# ============================================================

BASE_URL = "https://neon.today"
LOGIN_URL = BASE_URL + "/welcome/login"
PTP_URL = BASE_URL + "/advertise/ptp"

# The advertisement that receives credits from every account.
TARGET_ADVERT_MATCH = "https://gerbinn.netlify.app/"

MINIMUM_BALANCE = Decimal("5")

REQUEST_TIMEOUT = 25
POLL_INTERVAL = 30
DELAY_BETWEEN_ACCOUNTS = 2

GET_RETRIES = 3

UI_REFRESH = 0.5  # seconds between dashboard redraws

ANSI_RE = re.compile(r"\x1b\[[0-9;?]*[A-Za-z]")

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
    "hide_cursor": "\x1b[?25l",
    "show_cursor": "\x1b[?25h",
    "clear": "\x1b[2J",
    "home": "\x1b[H",
}

USE_COLOR = __import__("sys").stdout.isatty() and os.environ.get("NO_COLOR") is None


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
# Shared statistics (thread-safe style, though script is sequential)
# ---------------------------------------------------------------------------
class AccountStats:
    def __init__(self, email):
        self.email = email
        self.balance = Decimal("0")
        self.allocated_total = 0
        self.successful = 0
        self.failed = 0
        self.below_threshold = 0
        self.ad_not_found = 0
        self.uncertain = 0
        self.status = "idle"  # idle, logging_in, scanning, allocating, below_threshold, ad_not_found, error, paused
        self.last_action = "—"
        self.last_log = ""
        self.lock = Lock()


class GlobalStats:
    def __init__(self, emails):
        self.accounts = {email: AccountStats(email) for email in emails}
        self.email_list = emails
        self.total_cycles = 0
        self.total_allocated_credits = 0
        self.total_successful = 0
        self.total_failed = 0
        self.total_below_threshold = 0
        self.total_ad_not_found = 0
        self.total_uncertain = 0
        self.start_time = time.time()
        self.logs = []
        self.lock = Lock()
        self.running = True
        self.current_index = 0

    def log(self, kind, text):
        with self.lock:
            self.logs.append((kind, str(text)))
            if len(self.logs) > 60:
                self.logs = self.logs[-60:]

    def uptime(self):
        return int(time.time() - self.start_time)

    def get_account(self, email):
        return self.accounts.get(email)


# ---------------------------------------------------------------------------
# Banner
# ---------------------------------------------------------------------------
def banner():
    print("\n" + "=" * 60)
    print("                NEON CREDIT MANAGER")
    print("=" * 60)
    print("                  CONTINUOUS MODE")
    print("=" * 60)
    print("       AUTOMATED MULTI-ACCOUNT CREDIT MANAGER")
    print("=" * 60)
    print("Press CTRL + C to stop the live session.")
    print("=" * 60)


# ---------------------------------------------------------------------------
# LOAD EMAILS
# ---------------------------------------------------------------------------
def load_emails():

    with open("emails.txt", "r", encoding="utf-8") as file:
        emails = list(dict.fromkeys(
            line.strip()
            for line in file
            if line.strip()
        ))

    if not emails:
        raise ValueError("No email accounts found in emails.txt.")

    for email in emails:
        if "@" not in email:
            raise ValueError(f"Invalid email address: {email}")

    return emails


# ---------------------------------------------------------------------------
# SHARED PASSWORD
# ---------------------------------------------------------------------------
def get_shared_password():

    print("\n[ SHARED PASSWORD ]")

    password = getpass.getpass(
        "Enter the password for all accounts: "
    )

    if not password.strip():
        raise ValueError("Password cannot be empty.")

    return password


# ---------------------------------------------------------------------------
# NUMBER CONVERSION
# ---------------------------------------------------------------------------
def get_number(value):

    try:
        cleaned = (
            value.strip()
            .replace(",", "")
            .replace("credits", "")
            .strip()
        )

        return Decimal(cleaned)

    except (InvalidOperation, AttributeError):
        return None


# ---------------------------------------------------------------------------
# SESSION
# ---------------------------------------------------------------------------
def create_session():

    session = requests.Session()

    session.headers.update({
        "User-Agent": (
            "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
            "AppleWebKit/537.36 Chrome/120.0.0.0 "
            "Safari/537.36"
        ),
        "Referer": LOGIN_URL
    })

    return session


# ---------------------------------------------------------------------------
# SAFE GET WITH RETRIES
# Used for normal page loading, NOT credit allocation.
# ============================================================

def safe_get(session, url):

    for attempt in range(1, GET_RETRIES + 1):

        try:
            response = session.get(
                url,
                timeout=REQUEST_TIMEOUT
            )

            response.raise_for_status()
            return response

        except requests.RequestException as error:

            print(
                f"Connection attempt {attempt}/{GET_RETRIES} failed: "
                f"{error}"
            )

            if attempt < GET_RETRIES:
                wait = attempt * 5
                print(f"Retrying in {wait} seconds...")
                time.sleep(wait)

    return None


# ---------------------------------------------------------------------------
# LOGIN
# ---------------------------------------------------------------------------
def login(session, email, password, stats):

    account = stats.get_account(email)
    if account:
        account.status = "logging_in"
        account.last_log = "Logging in..."

    print("Logging in...")

    page = safe_get(session, LOGIN_URL)

    if page is None:
        print("Could not open NEON login page.")
        if account:
            account.status = "error"
            account.last_log = "Login page failed"
        return False

    soup = BeautifulSoup(page.text, "html.parser")

    form = soup.find("form")

    if not form:
        print("Login form was not found.")
        if account:
            account.status = "error"
            account.last_log = "No login form"
        return False

    data = {}

    # Preserve hidden form fields.
    for field in form.find_all("input"):

        name = field.get("name")

        if name and field.get("type") == "hidden":
            data[name] = field.get("value", "")

    # Login field names from the original Phase 1 script.
    data["pochta"] = email
    data["password"] = password

    action = urljoin(
        page.url,
        form.get("action") or page.url
    )

    try:

        response = session.post(
            action,
            data=data,
            timeout=REQUEST_TIMEOUT,
            allow_redirects=True
        )

        response.raise_for_status()

        if "/welcome/login" in response.url:
            print("Login was rejected.")
            if account:
                account.status = "error"
                account.last_log = "Login rejected"
            stats.log("fail", f"{email[:15]}: login rejected")
            return False

        # Confirm the session through the protected dashboard.
        dashboard = load_dashboard(session)

        if dashboard is None:
            print("Could not verify the login session.")
            if account:
                account.status = "error"
                account.last_log = "Session verify failed"
            stats.log("fail", f"{email[:15]}: session verify failed")
            return False

        print("LOGIN VERIFIED.")
        if account:
            account.status = "scanning"
            account.last_log = "Login verified"
        stats.log("info", f"{email[:15]}: login verified")
        return True

    except requests.RequestException as error:

        print("Login error:", error)
        if account:
            account.status = "error"
            account.last_log = f"Login error: {error}"
        stats.log("fail", f"{email[:15]}: login error {error}")
        return False


# ---------------------------------------------------------------------------
# LOAD DASHBOARD
# ---------------------------------------------------------------------------
def load_dashboard(session):

    response = safe_get(session, PTP_URL)

    if response is None:
        return None

    if "/welcome/login" in response.url:
        return None

    soup = BeautifulSoup(response.text, "html.parser")

    if soup.select_one("#ba") is None:
        return None

    return soup


# ---------------------------------------------------------------------------
# READ ADVERTISEMENTS
# ---------------------------------------------------------------------------
def read_account(soup):

    balance_element = soup.select_one("#ba")

    if not balance_element:
        return None, []

    account_balance = get_number(
        balance_element.get_text(strip=True)
    )

    if account_balance is None:
        return None, []

    adverts = []

    for info in soup.select(".info[data-id]"):

        advert_id = info.get("data-id")

        credit_element = info.select_one(".updateable")

        if not advert_id or not credit_element:
            continue

        advert_balance = get_number(
            credit_element.get_text(strip=True)
        )

        if advert_balance is None:
            continue

        # Find the advertisement card.
        card = info.find_parent(class_="card-panel")

        if card is None:
            card = info.parent

        card_text = card.get_text(" ", strip=True)

        # Collect every link in the advertisement card.
        links = []

        for link in card.select("a[href]"):

            href = urljoin(
                BASE_URL,
                link.get("href", "")
            )

            links.append(href)

        # Use the visible title when available.
        title = card.find("b")

        if title:
            website = title.get_text(" ", strip=True)
        elif links:
            website = links[0]
        else:
            website = card_text[:150] or "Unknown advertisement"

        search_text = " ".join([
            website,
            card_text,
            " ".join(links)
        ]).lower()

        adverts.append({
            "id": advert_id,
            "website": website,
            "balance": advert_balance,
            "links": links,
            "search_text": search_text
        })

    return account_balance, adverts


# ---------------------------------------------------------------------------
# FIND THE DESIGNATED ADVERTISEMENT
# ---------------------------------------------------------------------------
def find_target_advert(adverts):

    target = TARGET_ADVERT_MATCH.strip().lower()

    target_host = urlsplit(target).hostname

    if not target_host:
        print("Invalid target advertisement URL.")
        return None

    matches = []

    for advert in adverts:

        search_text = advert["search_text"]

        # First check the visible card text and all its links.
        found = target in search_text

        # Also compare actual link hostnames.
        if not found:

            for link in advert["links"]:

                link_host = urlsplit(link).hostname

                if link_host == target_host:
                    found = True
                    break

        if found:
            matches.append(advert)

    if len(matches) == 1:
        return matches[0]

    if len(matches) > 1:

        print(
            "More than one advertisement matches the target URL. "
            "Skipping to avoid selecting the wrong advertisement."
        )

        return None

    print("Target advertisement was not found in this account.")

    print("Advertisements detected on this account:")

    if not adverts:
        print("No advertisements were detected.")

    for advert in adverts:
        print(
            f"  ID: {advert['id']} | "
            f"Name: {advert['website']}"
        )
        for link in advert["links"]:
            print("  Link:", link)

    return None


# ---------------------------------------------------------------------------
# CALCULATE ALLOCATION
# ---------------------------------------------------------------------------
def calculate_allocation(balance):

    if balance <= MINIMUM_BALANCE:
        return 0

    return int(
        balance.to_integral_value(
            rounding=ROUND_DOWN
        )
    )


# ---------------------------------------------------------------------------
# ALLOCATE CREDITS
# Uses the allocation endpoint from your original Phase 1 code.
# Does not automatically retry a credit-changing request.
# ============================================================

def allocate_credits(session, account_balance, advert, stats, email):

    amount = calculate_allocation(account_balance)

    if amount <= 0:
        return "SKIPPED", 0

    print("\n" + "-" * 50)
    print("LIVE CREDIT ALLOCATION")
    print("-" * 50)

    print("Advertisement:", advert["website"])
    print("Advertisement ID:", advert["id"])
    print("Account balance:", account_balance)
    print("Credits to allocate:", amount)
    print("Fractional credits preserved:", account_balance - amount)

    endpoint = (
        BASE_URL
        + f"/dash/add_credits_ptp/{advert['id']}/{amount}"
    )

    print("\nSubmitting allocation...")

    try:

        # This is the same endpoint and GET method
        # used by your original Phase 1 script.
        response = session.get(
            endpoint,
            timeout=REQUEST_TIMEOUT
        )

        response.raise_for_status()

    except requests.RequestException as error:

        print("\nALLOCATION RESULT IS UNCERTAIN.")
        print("Reason:", error)

        # Never automatically resend a possibly completed allocation.
        return "UNCERTAIN", 0

    print("Allocation request returned HTTP", response.status_code)

    # Allow the website time to update its balances.
    time.sleep(3)

    print("Verifying updated balances...")

    updated_soup = load_dashboard(session)

    if updated_soup is None:
        print("Could not verify the allocation.")
        return "UNCERTAIN", 0

    new_balance, new_adverts = read_account(updated_soup)

    updated_advert = next(
        (
            item for item in new_adverts
            if item["id"] == advert["id"]
        ),
        None
    )

    if new_balance is None or updated_advert is None:
        print("Updated account or advertisement was not found.")
        return "UNCERTAIN", 0

    expected_account_balance = account_balance - amount

    expected_advert_balance = advert["balance"] + amount

    print("\nALLOCATION VERIFICATION")
    print("Old account balance:", account_balance)
    print("New account balance:", new_balance)
    print("Old advertisement credits:", advert["balance"])
    print("New advertisement credits:", updated_advert["balance"])

    if (
        new_balance == expected_account_balance
        and updated_advert["balance"] == expected_advert_balance
    ):

        print("\nALLOCATION VERIFIED SUCCESSFULLY.")
        return "SUCCESS", amount

    print("\nWARNING: Allocation could not be verified.")
    print("This account will be paused to prevent duplicate allocation.")

    return "UNCERTAIN", 0


# ---------------------------------------------------------------------------
# PROCESS ONE ACCOUNT DURING A LIVE CYCLE
# ---------------------------------------------------------------------------
def process_account(account, password, stats):

    email = account["email"]
    session = account["session"]
    acct_stats = stats.get_account(email)

    if account["paused"]:
        acct_stats.status = "paused"
        acct_stats.last_action = "Paused (uncertain allocation)"
        stats.log("warn", f"{email[:15]}: paused (uncertain allocation)")
        print("Account paused because a previous allocation was uncertain.")
        return

    print("\n" + "=" * 55)
    print("ACCOUNT:", email)
    print("=" * 55)

    # Keep using the existing session when possible.
    soup = None

    if not account["logged_in"]:

        acct_stats.status = "logging_in"
        acct_stats.last_action = "Logging in..."
        stats.log("info", f"{email[:15]}: logging in")

        if login(session, email, password, stats):
            account["logged_in"] = True

    if account["logged_in"]:

        acct_stats.status = "scanning"
        acct_stats.last_action = "Loading dashboard..."
        soup = load_dashboard(session)

        # Session may have expired.
        if soup is None:

            print("Session expired. Reconnecting...")

            account["logged_in"] = False

            if login(session, email, password, stats):

                account["logged_in"] = True
                soup = load_dashboard(session)

    if soup is None:

        print("Could not access this account.")
        stats.total_failed += 1
        acct_stats.failed += 1
        acct_stats.status = "error"
        acct_stats.last_action = "Access failed"
        stats.log("fail", f"{email[:15]}: access failed")
        return

    # Read current balance and advertisements.
    balance, adverts = read_account(soup)

    if balance is None:

        print("Could not read account credits.")
        stats.total_failed += 1
        acct_stats.failed += 1
        acct_stats.status = "error"
        acct_stats.last_action = "Balance read failed"
        stats.log("fail", f"{email[:15]}: balance read failed")
        return

    acct_stats.balance = balance
    print("LIVE AVAILABLE BALANCE:", balance)
    stats.log("info", f"{email[:15]}: balance {balance}")

    # Check eligibility separately for each account.
    if balance <= MINIMUM_BALANCE:

        print("Balance is 5 or less. Waiting for more credits.")
        acct_stats.status = "below_threshold"
        acct_stats.last_action = f"Below threshold ({balance})"
        stats.total_below_threshold += 1
        acct_stats.below_threshold += 1
        stats.log("warn", f"{email[:15]}: below threshold ({balance})")
        return

    amount = calculate_allocation(balance)

    print("Eligible whole-number credits:", amount)

    # Automatically locate the same designated advertisement.
    acct_stats.status = "scanning"
    acct_stats.last_action = "Finding target ad..."
    advert = find_target_advert(adverts)

    if advert is None:

        stats.total_ad_not_found += 1
        acct_stats.ad_not_found += 1
        acct_stats.status = "ad_not_found"
        acct_stats.last_action = "Target ad not found"
        stats.log("warn", f"{email[:15]}: target ad not found")
        return

    print("\nDesignated advertisement selected automatically.")
    print("Advertisement:", advert["website"])
    print("Advertisement ID:", advert["id"])

    acct_stats.status = "allocating"
    acct_stats.last_action = f"Allocating {amount} credits..."

    status, allocated = allocate_credits(
        session,
        balance,
        advert,
        stats,
        email
    )

    if status == "SUCCESS":

        acct_stats.successful += 1
        acct_stats.allocated_total += allocated
        stats.total_successful += 1
        stats.total_allocated_credits += allocated
        acct_stats.last_action = f"Allocated {allocated} credits"
        stats.log("ok", f"{email[:15]}: allocated {allocated} credits to {advert['website'][:25]}...")

    elif status == "UNCERTAIN":

        account["paused"] = True
        stats.total_uncertain += 1
        acct_stats.uncertain += 1
        acct_stats.status = "paused"
        acct_stats.last_action = "Paused (uncertain)"
        stats.log("fail", f"{email[:15]}: uncertain allocation, paused")

    elif status == "SKIPPED":

        stats.total_below_threshold += 1
        acct_stats.below_threshold += 1
        acct_stats.status = "below_threshold"
        acct_stats.last_action = "Skipped (below threshold)"


# ---------------------------------------------------------------------------
# Dashboard rendering
# ---------------------------------------------------------------------------
def render_dashboard(stats, emails):
    W, H = get_terminal_size()
    W = max(40, min(W, 100))

    now = time.time()
    uptime = stats.uptime()
    up_h = uptime // 3600
    up_m = (uptime % 3600) // 60
    up_s = uptime % 60

    lines = []

    # ── Header ──
    lines.append(c("bold", c("cyan", "╔══ NEON Credit Manager (Live) ══╗")))
    lines.append(c("bold", f"║ Status: {c('green', 'SCANNING'):<10}  Accounts: {len(emails)}  Uptime: {up_h:02d}:{up_m:02d}:{up_s:02d} ║"))
    lines.append(c("bold", c("cyan", "╠════════════════════════════════════╣")))

    # ── Global stats ──
    lines.append(f"║ {c('white', 'Successful:')} {c('green', str(stats.total_successful)):>4}  "
                 f"{c('white', 'Credits:')} {c('green', str(stats.total_allocated_credits)):>5}  "
                 f"{c('white', 'Failed:')} {c('red', str(stats.total_failed)):>3}  "
                 f"{c('white', 'Cycles:')} {c('magenta', str(stats.total_cycles)):>4} ║")
    lines.append(f"║ {c('white', 'Below Threshold:')} {c('yellow', str(stats.total_below_threshold)):>3}  "
                 f"{c('white', 'Ad Not Found:')} {c('yellow', str(stats.total_ad_not_found)):>3}  "
                 f"{c('white', 'Uncertain:')} {c('yellow', str(stats.total_uncertain)):>3} ║")
    lines.append(c("bold", c("cyan", "╠════════════════════════════════════╣")))

    # ── Per-account table ──
    lines.append(f"║ {c('bold', 'Account Table')}")
    for email in emails:
        acct = stats.accounts[email]
        mark = "●" if acct.status in ("scanning", "allocating") else "○"
        short_email = fit(email[:22] + ("…" if len(email) > 22 else ""), 24)
        bal_str = str(acct.balance) if acct.balance != 0 else "—"
        line = (f"║ {mark} {fit(short_email, 24)} "
                f"Bal:{fit(bal_str, 8)} "
                f"Alloc:{acct.allocated_total} "
                f"{c('green' if acct.successful > 0 else 'white', f'v{acct.successful}')} "
                f"{c('red' if acct.failed > 0 else 'white', f'f{acct.failed}')} "
                f"{acct.status}")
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
    lines.append(c("white", "Press Ctrl+C to stop  |  Polling every 30s"))

    return "\n".join(lines)


# ---------------------------------------------------------------------------
# MAIN LIVE SESSION
# ---------------------------------------------------------------------------
def main():

    # Clear screen + hide cursor for dashboard
    sys.stdout.write(COLORS["clear"] + COLORS["hide_cursor"])
    sys.stdout.flush()

    banner()

    print("\nLoading account emails...")

    emails = load_emails()

    print("Accounts loaded:", len(emails))

    password = get_shared_password()

    # Create one persistent session per account.
    accounts = []

    for email in emails:

        accounts.append({
            "email": email,
            "session": create_session(),
            "logged_in": False,
            "paused": False
        })

    stats = GlobalStats(emails)

    print("\nLIVE SESSION STARTED.")
    print("Checking all accounts continuously.")
    print("Polling interval:", POLL_INTERVAL, "seconds")
    print("Target advertisement:", TARGET_ADVERT_MATCH)

    try:

        while True:

            stats.total_cycles += 1

            # Redraw dashboard at start of cycle
            sys.stdout.write(COLORS["home"] + render_dashboard(stats, emails))
            sys.stdout.flush()

            print("\n\n")
            print("#" * 60)
            print("LIVE SCAN CYCLE:", stats.total_cycles)
            print("Checking time:", time.strftime("%Y-%m-%d %H:%M:%S"))
            print("#" * 60)

            for index, account in enumerate(accounts, 1):

                stats.current_index = index - 1

                # Redraw dashboard before each account
                sys.stdout.write(COLORS["home"] + render_dashboard(stats, emails))
                sys.stdout.flush()

                print(
                    f"\nACCOUNT {index} OF {len(accounts)}"
                )

                process_account(
                    account,
                    password,
                    stats
                )

                if index < len(accounts):
                    time.sleep(DELAY_BETWEEN_ACCOUNTS)

            # Redraw dashboard at end of cycle
            sys.stdout.write(COLORS["home"] + render_dashboard(stats, emails))
            sys.stdout.flush()

            print("\n" + "=" * 60)
            print("LIVE CYCLE COMPLETED")
            print("Successful allocations:", stats.total_successful)
            print("Total verified credits allocated:", stats.total_allocated_credits)
            print("Accounts below threshold:", stats.total_below_threshold)
            print("Advertisements not found:", stats.total_ad_not_found)
            print("Failed checks:", stats.total_failed)
            print("Uncertain allocations:", stats.total_uncertain)
            print("=" * 60)

            print(
                f"\nNext balance check in {POLL_INTERVAL} seconds..."
            )

            # Sleep with dashboard updates
            end_sleep = time.time() + POLL_INTERVAL
            while time.time() < end_sleep and stats.running:
                remaining = int(end_sleep - time.time())
                sys.stdout.write(COLORS["home"] + render_dashboard(stats, emails))
                sys.stdout.flush()
                time.sleep(UI_REFRESH)

    except KeyboardInterrupt:

        print("\n\nLIVE SESSION STOPPED BY USER.")

    finally:

        stats.running = False

        for account in accounts:
            account["session"].close()

        sys.stdout.write(COLORS["show_cursor"] + COLORS["reset"] + "\n")
        sys.stdout.flush()

        print("\n" + "=" * 60)
        print("              FINAL LIVE SESSION REPORT")
        print("=" * 60)

        print("Completed scan cycles:", stats.total_cycles)
        print("Successful allocations:", stats.total_successful)
        print("Verified credits allocated:", stats.total_allocated_credits)
        print("Below-threshold checks:", stats.total_below_threshold)
        print("Advertisement not found:", stats.total_ad_not_found)
        print("Failed checks:", stats.total_failed)
        print("Uncertain allocations:", stats.total_uncertain)

        print("=" * 60)
        print("NEON CREDIT MANAGER CLOSED.")


# ============================================================
# ENTRY POINT
# ============================================================

if __name__ == "__main__":

    try:
        main()

    except Exception as error:
        print("\nFATAL ERROR:", error)
