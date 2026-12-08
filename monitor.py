
import os
import re
import sys
import asyncio
import requests
from datetime import datetime
from playwright.async_api import async_playwright

# ==============================
# CONFIGURATION
# ==============================

BLS_URL = os.getenv("BLS_LOGIN_URL", "")
EMAIL = os.getenv("BLS_EMAIL", "")
PASSWORD = os.getenv("BLS_PASSWORD", "")

BOT_TOKEN = os.getenv("TELEGRAM_BOT_TOKEN", "")
CHAT_ID = os.getenv("TELEGRAM_CHAT_ID", "")

REPO = os.getenv("GITHUB_REPOSITORY", "")
GH_TOKEN = os.getenv("GH_TOKEN", "")

WORKFLOW_FILE = "monitor.yml"

SECURITY_WORDS = [
    "captcha",
    "verify you are human",
    "one time password",
    "otp",
    "verification code",
    "unusual activity",
    "security notification",
    "account has been blocked",
    "suspended",
    "access denied"
]

NO_SLOTS = [
    "no slots available",
    "no appointment slots available"
]


# ==============================
# TELEGRAM
# ==============================

def notify(title, message):
    if not BOT_TOKEN or not CHAT_ID:
        print("Telegram credentials missing.")
        return

    text = (
        "━━━━━━━━━━━━━━━━━━\n"
        "🔔 BLS SLOT MONITOR\n"
        f"📌 {title}\n"
        "━━━━━━━━━━━━━━━━━━\n"
        f"🕒 {datetime.now().astimezone().strftime('%Y-%m-%d %H:%M:%S %Z')}\n"
        f"🌐 {BLS_URL}\n\n"
        f"{message}\n"
        "━━━━━━━━━━━━━━━━━━"
    )

    try:
        response = requests.post(
            f"https://api.telegram.org/bot{BOT_TOKEN}/sendMessage",
            data={"chat_id": CHAT_ID, "text": text},
            timeout=20
        )
        response.raise_for_status()
        print("Telegram notification sent.")
    except requests.RequestException as error:
        print("Telegram error:", error)


# ==============================
# STOP FUTURE SCHEDULED RUNS
# ==============================

def disable_workflow():
    if not REPO or not GH_TOKEN:
        print("Cannot disable workflow: GitHub token unavailable.")
        return

    url = (
        f"https://api.github.com/repos/{REPO}/actions/"
        f"workflows/{WORKFLOW_FILE}/disable"
    )

    try:
        response = requests.put(
            url,
            headers={
                "Authorization": f"Bearer {GH_TOKEN}",
                "Accept": "application/vnd.github+json",
                "X-GitHub-Api-Version": "2022-11-28"
            },
            timeout=20
        )
        response.raise_for_status()
        print("Scheduled monitoring disabled.")
    except requests.RequestException as error:
        print("Could not disable workflow:", error)


def stop(title, message):
    notify(title, message)
    disable_workflow()
    sys.exit(0)


# ==============================
# PAGE HELPERS
# ==============================

async def page_text(page):
    return (await page.locator("body").inner_text()).lower()


async def check_security(page):
    text = await page_text(page)
    return [word for word in SECURITY_WORDS if word in text]


async def click_text(page, expression, description, timeout=12000):
    locator = page.get_by_text(
        re.compile(expression, re.I)
    ).first

    await locator.wait_for(state="visible", timeout=timeout)
    await locator.click(timeout=timeout)

    print("Clicked:", description)


async def find_visible(locator):
    count = await locator.count()

    for index in range(count):
        item = locator.nth(index)
        try:
            if await item.is_visible():
                return item
        except Exception:
            pass

    return None


# ==============================
# NORMAL LOGIN
# ==============================

async def login_if_needed(page):
    print("Checking BLS login status...")

    password_field = await find_visible(
        page.locator('input[type="password"]')
    )

    if not password_field:
        print("No login form detected. Checking existing session.")
        return

    email_fields = page.locator(
        'input[type="email"], '
        'input[name*="email" i], '
        'input[id*="email" i], '
        'input[placeholder*="email" i]'
    )

    email_field = await find_visible(email_fields)

    if not email_field:
        text_fields = page.locator('input[type="text"]')
        visible_fields = []

        for index in range(await text_fields.count()):
            item = text_fields.nth(index)
            if await item.is_visible():
                visible_fields.append(item)

        if len(visible_fields) == 1:
            email_field = visible_fields[0]

    if not email_field:
        stop(
            "LOGIN ERROR",
            "Could not identify the email field. "
            "Check the BLS login page and its form."
        )

    if not EMAIL or not PASSWORD:
        stop("LOGIN ERROR", "BLS credentials are missing.")

    print("Filling normal login form.")

    await email_field.fill(EMAIL)
    await password_field.fill(PASSWORD)

    submit = await find_visible(
        page.locator(
            'button[type="submit"], input[type="submit"]'
        )
    )

    if not submit:
        submit = await find_visible(
            page.get_by_role(
                "button",
                name=re.compile(r"login|log in|sign in", re.I)
            )
        )

    if not submit:
        stop("LOGIN ERROR", "Login button was not identified.")

    await submit.click()

    await page.wait_for_timeout(8000)

    challenges = await check_security(page)

    if challenges:
        stop(
            "SECURITY CHALLENGE",
            "BLS requested verification: "
            + ", ".join(challenges)
            + ". Monitoring has been disabled. Complete verification manually."
        )

    remaining_password = await find_visible(
        page.locator('input[type="password"]')
    )

    if remaining_password:
        stop(
            "LOGIN FAILED",
            "The login form is still visible after submission. "
            "Check your credentials or the BLS login page."
        )

    print("Login form disappeared. Continuing.")


# ==============================
# APPOINTMENT NAVIGATION
# ==============================

async def open_appointment(page):
    text = await page_text(page)

    if "more actions" not in text:
        await click_text(
            page,
            r"^manage appointment$",
            "Manage Appointment"
        )
        await page.wait_for_timeout(3000)

    challenges = await check_security(page)

    if challenges:
        stop(
            "SECURITY WARNING",
            "Verification appeared while opening Manage Appointment."
        )

    await click_text(
        page,
        r"^more actions$",
        "More Actions"
    )

    await click_text(
        page,
        r"continue to slot selection",
        "Continue to Slot Selection"
    )

    await page.wait_for_timeout(5000)


# ==============================
# SLOT CHECK
# ==============================

async def check_slots(page):
    print("Checking appointment slots...")

    # Wait for the appointment screen.
    try:
        await page.get_by_text(
            re.compile(
                r"appointment slots|select appointment date",
                re.I
            )
        ).first.wait_for(timeout=20000)
    except Exception:
        pass

    challenges = await check_security(page)

    if challenges:
        stop(
            "SECURITY WARNING",
            "BLS displayed a security or verification challenge."
        )

    text = await page_text(page)

    if any(phrase in text for phrase in NO_SLOTS):
        notify(
            "NO SLOTS AVAILABLE",
            "BLS explicitly displayed its no-slots message.\n"
            "Monitoring will continue."
        )
        print("No slots.")
        return

    if (
        "appointment slots" in text
        or "select appointment date" in text
    ):
        stop(
            "🚨 POSSIBLE SLOTS",
            "The appointment screen loaded, but no recognized "
            "no-slots message appeared.\n"
            "Availability is NOT confirmed. Open BLS and verify manually."
        )

    stop(
        "UNKNOWN PAGE",
        "The expected appointment screen could not be verified. "
        "Monitoring has been disabled to avoid unreliable checks."
    )


# ==============================
# MAIN
# ==============================

async def main():
    if not all([BLS_URL, EMAIL, PASSWORD, BOT_TOKEN, CHAT_ID]):
        raise RuntimeError("One or more required environment variables are missing.")

    print("Starting BLS monitoring.")

    async with async_playwright() as playwright:

        browser = await playwright.chromium.launch(
            headless=True
        )

        context = await browser.new_context(
            viewport={"width": 1365, "height": 900}
        )

        page = await context.new_page()

        try:
            await page.goto(
                BLS_URL,
                wait_until="domcontentloaded",
                timeout=60000
            )

            await page.wait_for_timeout(3000)

            challenges = await check_security(page)

            if challenges:
                stop(
                    "SECURITY WARNING",
                    "BLS displayed a security or verification challenge."
                )

            await login_if_needed(page)
            await open_appointment(page)
            await check_slots(page)

        finally:
            await browser.close()


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except SystemExit:
        raise
    except Exception as error:
        notify(
            "MONITORING ERROR",
            f"An unexpected error occurred: {type(error).__name__}: {error}"
        )
        raise
