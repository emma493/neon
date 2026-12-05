import random
import re
import time
from urllib.parse import urljoin
from bs4 import BeautifulSoup
import requests

# ============================================================
# NEON ACCOUNT & PTP CREATOR BOT (TERMINAL / REQUESTS)
# ============================================================

BASE_URL = "https://neon.today"
REGISTER_URL = BASE_URL + "/welcome/register"
LOGIN_URL = BASE_URL + "/welcome/login"
ID_URL = BASE_URL + "/dash/andrusha"
ADD_PTP_URL = BASE_URL + "/dash/add_ptp"
PTP_MANAGE_URL = BASE_URL + "/advertise/ptp"

EMAIL_TEMPLATE = "gerbonscott{n}@gmail.com"
INFO_TEMPLATE = "gerbon{n}, {user_id}"
PASSWORD = "emma7233"
PTP_URL = "https://gerbinn.netlify.app/"

GEO_VALUE = "US"       # USA (1.2 Credits per visit)
MOBILITY_VALUE = "2"   # only on desktop
CAPTCHA_CHARS = list("123ABab")

INFO_FILE = "INFO.txt"
EMAILS_FILE = "Emails.txt"

REQUEST_TIMEOUT = 25
MAX_REG_ATTEMPTS = 6
MAX_LOGIN_ATTEMPTS = 3
MAX_PTP_ATTEMPTS = 3
DELAY_BETWEEN_ACCOUNTS = 2

EMAIL_TAKEN_RE = re.compile(
    r"(already|exist|taken|in use|used|registered).*(email|e-mail|account|user)"
    r"|(email|e-mail|account|user).*(already|exist|taken|in use|used)",
    re.I,
)


def create_session():
    session = requests.Session()
    session.headers.update({
        "User-Agent": (
            "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
            "AppleWebKit/537.36 (KHTML, like Gecko) "
            "Chrome/124.0.0.0 Safari/537.36"
        ),
    })
    return session


def get_prompts():
    while True:
        raw_next = input("Next account number: ").strip()
        try:
            next_num = int(raw_next)
            if next_num > 0:
                break
        except ValueError:
            pass
        print("Please enter a valid positive number (e.g. 19).")

    while True:
        raw_count = input("How many accounts: ").strip()
        try:
            count = int(raw_count)
            if count > 0:
                break
        except ValueError:
            pass
        print("Please enter a valid positive number (e.g. 20).")

    return next_num, count


def init_output_files():
    with open(INFO_FILE, "a", encoding="utf-8"):
        pass
    with open(EMAILS_FILE, "a", encoding="utf-8"):
        pass


def append_account_files(info_line, email_address):
    with open(INFO_FILE, "a", encoding="utf-8") as f_info:
        f_info.write(info_line.strip() + "\n")

    with open(EMAILS_FILE, "a", encoding="utf-8") as f_emails:
        f_emails.write(email_address.strip() + ",\n")


def extract_form_payload(soup, page_url, form_index=0):
    forms = soup.find_all("form")
    if not forms or form_index >= len(forms):
        return page_url, {}

    form = forms[form_index]
    payload = {}

    for inp in form.find_all(["input", "select", "textarea"]):
        name = inp.get("name")
        if not name:
            continue

        tag = inp.name.lower()
        inp_type = (inp.get("type") or "").lower()

        if tag == "input":
            if inp_type in ("hidden", "text", "email", "password"):
                payload[name] = inp.get("value", "")
            elif inp_type == "checkbox":
                if inp.has_attr("checked") or name == "read":
                    payload[name] = inp.get("value") or "on"
            elif inp_type == "submit":
                if inp.get("value"):
                    payload[name] = inp.get("value")
        elif tag == "select":
            selected = inp.find("option", selected=True) or inp.find("option")
            if selected:
                payload[name] = selected.get("value", "")
        elif tag == "textarea":
            payload[name] = inp.text or ""

    raw_action = (form.get("action") or "").strip()
    action = urljoin(page_url, raw_action) if raw_action else page_url
    return action, payload


def extract_diagnostics(html_text):
    soup = BeautifulSoup(html_text, "html.parser")
    selectors = [
        ".materialize-red-text",
        ".red-text",
        ".card-panel.red",
        ".card-panel.red.lighten-2",
        ".helper-text.invalid",
        ".error",
        ".alert",
        ".toast",
    ]
    for sel in selectors:
        for el in soup.select(sel):
            txt = " ".join(el.get_text(" ", strip=True).split())
            if txt and len(txt) < 250:
                return txt

    # Fallback: check main/card-panel text if no explicit error class matched
    panel = soup.select_one(".card-panel")
    if panel:
        txt = " ".join(panel.get_text(" ", strip=True).split())
        if txt:
            return txt[:180]
    return ""


def pick_captcha(tried):
    pool = [c for c in CAPTCHA_CHARS if c not in tried]
    if not pool:
        tried.clear()
        pool = list(CAPTCHA_CHARS)
    choice = random.choice(pool)
    tried.append(choice)
    return choice


def register_account(session, email):
    tried_captcha = []

    for attempt in range(1, MAX_REG_ATTEMPTS + 1):
        captcha = pick_captcha(tried_captcha)
        print(
            f"  [Register] Attempt {attempt}/{MAX_REG_ATTEMPTS} "
            f"for {email} (captcha: {captcha})..."
        )

        resp = session.get(
            REGISTER_URL,
            headers={"Referer": REGISTER_URL},
            timeout=REQUEST_TIMEOUT,
        )
        resp.raise_for_status()

        soup = BeautifulSoup(resp.text, "html.parser")
        action, payload = extract_form_payload(soup, resp.url)

        payload["email"] = email
        payload["password"] = PASSWORD
        payload["captcha"] = captcha
        payload["read"] = payload.get("read") or "on"

        post_resp = session.post(
            action,
            data=payload,
            headers={"Referer": resp.url},
            timeout=REQUEST_TIMEOUT,
            allow_redirects=True,
        )
        post_resp.raise_for_status()

        if "You are registered" in post_resp.text:
            print("  [Register] Success.")
            return True

        diag = extract_diagnostics(post_resp.text)
        detail = f" [HTTP {post_resp.status_code} @ {post_resp.url}]"
        if diag:
            detail += f" -> {diag}"
        print(f"  [Register] Rejected.{detail}")

        if diag and EMAIL_TAKEN_RE.search(diag) and "captcha" not in diag.lower():
            return "EMAIL_TAKEN"

        time.sleep(1)

    return False


def login_account(session, email):
    for attempt in range(1, MAX_LOGIN_ATTEMPTS + 1):
        print(f"  [Login] Attempt {attempt}/{MAX_LOGIN_ATTEMPTS} for {email}...")

        resp = session.get(
            LOGIN_URL,
            headers={"Referer": REGISTER_URL},
            timeout=REQUEST_TIMEOUT,
        )
        resp.raise_for_status()

        soup = BeautifulSoup(resp.text, "html.parser")
        action, payload = extract_form_payload(soup, resp.url)

        payload["pochta"] = email
        payload["password"] = PASSWORD

        post_resp = session.post(
            action,
            data=payload,
            headers={"Referer": resp.url},
            timeout=REQUEST_TIMEOUT,
            allow_redirects=True,
        )
        post_resp.raise_for_status()

        if "/welcome/login" not in post_resp.url:
            check = session.get(
                ID_URL,
                headers={"Referer": post_resp.url},
                timeout=REQUEST_TIMEOUT,
                allow_redirects=True,
            )
            check.raise_for_status()
            if "/welcome/login" not in check.url:
                print("  [Login] Verified.")
                return check.text

        diag = extract_diagnostics(post_resp.text)
        print(f"  [Login] Failed{f' -> {diag}' if diag else ''}.")
        time.sleep(1)

    return None


def fetch_user_id(session, andrusha_html=None):
    html = andrusha_html
    if html is None:
        resp = session.get(ID_URL, timeout=REQUEST_TIMEOUT, allow_redirects=True)
        resp.raise_for_status()
        html = resp.text

    soup = BeautifulSoup(html, "html.parser")
    for p in soup.find_all("p"):
        if "Your id:" in p.get_text():
            b_tag = p.find("b")
            if b_tag and b_tag.get_text(strip=True):
                return b_tag.get_text(strip=True)

    match = re.search(r"Your id:\s*</?b?>?\s*([a-f0-9]{16,64})", html, re.I)
    if match:
        return match.group(1).strip()

    return None


def add_ptp_campaign(session):
    for attempt in range(1, MAX_PTP_ATTEMPTS + 1):
        print(f"  [PTP] Adding {PTP_URL} (attempt {attempt}/{MAX_PTP_ATTEMPTS})...")

        resp = session.get(
            ADD_PTP_URL,
            headers={"Referer": ID_URL},
            timeout=REQUEST_TIMEOUT,
            allow_redirects=True,
        )
        resp.raise_for_status()

        soup = BeautifulSoup(resp.text, "html.parser")
        action, payload = extract_form_payload(soup, resp.url)

        payload["url"] = PTP_URL
        payload["geo"] = GEO_VALUE
        payload["mobility"] = MOBILITY_VALUE
        payload.setdefault("d_limit", "0")
        payload.setdefault("h_limit", "0")
        payload.setdefault("m_limit", "0")
        payload.setdefault("browsera", "All")
        payload.setdefault("empty_ref", "1")

        post_resp = session.post(
            action,
            data=payload,
            headers={"Referer": resp.url},
            timeout=REQUEST_TIMEOUT,
            allow_redirects=True,
        )
        post_resp.raise_for_status()

        if "Advertisement successfully added" in post_resp.text:
            print("  [PTP] Advertisement successfully added.")
            session.get(
                PTP_MANAGE_URL,
                headers={"Referer": post_resp.url},
                timeout=REQUEST_TIMEOUT,
            )
            return True

        diag = extract_diagnostics(post_resp.text)
        print(f"  [PTP] Failed{f' -> {diag}' if diag else ''}.")
        time.sleep(1)

    return False


def logout_session(session):
    try:
        resp = session.get(PTP_MANAGE_URL, timeout=REQUEST_TIMEOUT)
        soup = BeautifulSoup(resp.text, "html.parser")
        for a in soup.find_all("a", href=True):
            href = a["href"]
            if any(k in href.lower() for k in ("logout", "exit", "signout")):
                target = urljoin(resp.url, href)
                if "#exitmodal" not in target:
                    session.get(target, timeout=REQUEST_TIMEOUT, allow_redirects=True)
                    break
    except requests.RequestException:
        pass
    finally:
        session.close()


def main():
    current_num, total_accounts = get_prompts()
    init_output_files()

    print(f"\nInitialized '{INFO_FILE}' and '{EMAILS_FILE}'.")
    print(f"Starting from #{current_num} for {total_accounts} account(s)...\n")

    created_count = 0

    while created_count < total_accounts:
        email = EMAIL_TEMPLATE.format(n=current_num)
        print(f"[{created_count + 1}/{total_accounts}] Processing #{current_num} ({email})...")

        session = create_session()

        try:
            reg_status = register_account(session, email)
            if reg_status == "EMAIL_TAKEN":
                print(f"  [Skip] {email} already exists; moving to #{current_num + 1}.")
                current_num += 1
                continue
            if not reg_status:
                print(f"  [Error] Could not register {email}; skipping to next number.")
                current_num += 1
                continue

            andrusha_html = login_account(session, email)
            if not andrusha_html:
                print(f"  [Error] Could not sign in as {email}; skipping to next number.")
                current_num += 1
                continue

            user_id = fetch_user_id(session, andrusha_html)
            if not user_id:
                print(f"  [Error] Could not extract user ID for {email}; skipping to next number.")
                current_num += 1
                continue

            print(f"  [ID] Extracted ID: {user_id}")

            ptp_ok = add_ptp_campaign(session)
            if not ptp_ok:
                print(f"  [Warning] PTP add did not confirm for {email}, saving account anyway.")

            info_line = INFO_TEMPLATE.format(n=current_num, user_id=user_id)
            append_account_files(info_line, email)

            created_count += 1
            print(f"  [Saved] {info_line} | {email},")
            current_num += 1

        except requests.RequestException as exc:
            print(f"  [Network Error] {exc}")
            current_num += 1
        finally:
            logout_session(session)

        if created_count < total_accounts and DELAY_BETWEEN_ACCOUNTS > 0:
            time.sleep(DELAY_BETWEEN_ACCOUNTS)

    print("\nDone!")
    print(f"Created {created_count} account(s). Results written to {INFO_FILE} and {EMAILS_FILE}.")


if __name__ == "__main__":
    main()