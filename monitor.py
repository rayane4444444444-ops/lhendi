
import os
import re
import sys
import asyncio
import requests
from datetime import datetime
from playwright.async_api import async_playwright


# ==========================================
# CONFIGURATION
# ==========================================

BLS_URL = os.getenv("BLS_LOGIN_URL", "")
EMAIL = os.getenv("BLS_EMAIL", "")
PASSWORD = os.getenv("BLS_PASSWORD", "")

BOT_TOKEN = os.getenv("TELEGRAM_BOT_TOKEN", "")
CHAT_ID = os.getenv("TELEGRAM_CHAT_ID", "")

NO_SLOTS = [
    "no slots available",
    "no appointment slots available",
    "no slots are available",
    "no appointment slots are available",
    "there are no available slots",
]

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
    "access denied",
]


# ==========================================
# CUSTOM STOP FOR CURRENT RUN ONLY
# ==========================================

class MonitorStop(Exception):
    pass


def stop(title, message):
    notify(title, message)
    print(f"{title}: {message}")
    raise MonitorStop(message)


# ==========================================
# TELEGRAM NOTIFICATIONS
# ==========================================

def notify(title, message):

    if not BOT_TOKEN or not CHAT_ID:
        print("Telegram credentials missing.")
        return False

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
            data={
                "chat_id": CHAT_ID,
                "text": text,
            },
            timeout=20,
        )

        response.raise_for_status()

        result = response.json()

        if not result.get("ok"):
            print("Telegram rejected notification:", result)
            return False

        print("Telegram notification sent.")
        return True

    except (requests.RequestException, ValueError) as error:
        print("Telegram error:", error)
        return False


# ==========================================
# PAGE HELPERS
# ==========================================

async def page_text(page):
    return (await page.locator("body").inner_text()).lower()


async def check_security(page):

    text = await page_text(page)

    return [
        word for word in SECURITY_WORDS
        if word in text
    ]


async def click_text(
    page,
    expression,
    description,
    timeout=12000
):

    locator = page.get_by_text(
        re.compile(expression, re.I)
    ).first

    await locator.wait_for(
        state="visible",
        timeout=timeout
    )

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


# ==========================================
# LOGIN
# ==========================================

async def login_if_needed(page):

    print("Checking BLS login status...")

    password_field = await find_visible(
        page.locator('input[type="password"]')
    )

    if not password_field:

        print(
            "No login form detected. "
            "Checking existing session."
        )

        return

    email_fields = page.locator(
        'input[type="email"], '
        'input[name*="email" i], '
        'input[id*="email" i], '
        'input[placeholder*="email" i]'
    )

    email_field = await find_visible(email_fields)

    if not email_field:

        text_fields = page.locator(
            'input[type="text"]'
        )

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
            "Could not identify the BLS email field. "
            "Manual inspection is required."
        )

    if not EMAIL or not PASSWORD:

        stop(
            "LOGIN ERROR",
            "BLS credentials are missing."
        )

    print("Filling BLS login form.")

    await email_field.fill(EMAIL)
    await password_field.fill(PASSWORD)

    submit = await find_visible(
        page.locator(
            'button[type="submit"], '
            'input[type="submit"]'
        )
    )

    if not submit:

        submit = await find_visible(
            page.get_by_role(
                "button",
                name=re.compile(
                    r"login|log in|sign in",
                    re.I
                )
            )
        )

    if not submit:

        stop(
            "LOGIN ERROR",
            "Login button was not identified."
        )

    await submit.click()

    await page.wait_for_timeout(8000)

    challenges = await check_security(page)

    if challenges:

        stop(
            "SECURITY CHALLENGE",
            "BLS requested additional verification: "
            + ", ".join(challenges)
            + ". Manual verification may be required."
        )

    remaining_password = await find_visible(
        page.locator('input[type="password"]')
    )

    if remaining_password:

        stop(
            "LOGIN FAILED",
            "The login form is still visible. "
            "Check your credentials or the BLS page."
        )

    print("Login form disappeared. Continuing.")


# ==========================================
# APPOINTMENT NAVIGATION
# ==========================================

async def open_appointment(page):

    print("Opening appointment section...")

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
            "Verification appeared while opening "
            "Manage Appointment."
        )

    await click_text(
        page,
        r"^more actions$",
        "More Actions"
    )

    await page.wait_for_timeout(1500)

    await click_text(
        page,
        r"continue to slot selection",
        "Continue to Slot Selection"
    )

    await page.wait_for_timeout(5000)

    print("Appointment navigation completed.")


# ==========================================
# APPOINTMENT SLOT CHECK
# ==========================================

async def check_slots(page):

    print("Checking appointment availability...")

    try:

        await page.get_by_text(
            re.compile(
                r"appointment slots|select appointment date",
                re.I
            )
        ).first.wait_for(timeout=20000)

    except Exception:

        print(
            "Expected appointment text was not detected "
            "during initial wait."
        )

    challenges = await check_security(page)

    if challenges:

        stop(
            "SECURITY WARNING",
            "BLS displayed a security or verification challenge."
        )

    text = await page_text(page)

    # CASE 1: Explicit no-slots message

    if any(phrase in text for phrase in NO_SLOTS):

        print("NO SLOTS AVAILABLE.")

        print(
            "Check completed successfully. "
            "The next scheduled run will continue."
        )

        return

    # CASE 2: Appointment screen detected,
    # but availability is not confirmed.

    if (
        "appointment slots" in text
        or "select appointment date" in text
    ):

        stop(
            "POSSIBLE APPOINTMENT AVAILABILITY",
            "The appointment page loaded, but the script "
            "could not confirm whether slots are available.\n\n"
            "This is NOT a confirmed appointment slot.\n"
            "Please open BLS and verify manually."
        )

    # CASE 3: Unknown page

    stop(
        "UNKNOWN PAGE",
        "The expected appointment page could not be verified.\n"
        "Manual inspection is required."
    )


# ==========================================
# MAIN MONITOR
# ==========================================

async def main():

    required_variables = [
        BLS_URL,
        EMAIL,
        PASSWORD,
        BOT_TOKEN,
        CHAT_ID,
    ]

    if not all(required_variables):

        raise RuntimeError(
            "One or more required environment variables "
            "are missing. Check GitHub Secrets."
        )

    print("================================")
    print("Starting BLS monitoring.")
    print("================================")

    async with async_playwright() as playwright:

        browser = await playwright.chromium.launch(
            headless=True
        )

        context = await browser.new_context(
            viewport={
                "width": 1365,
                "height": 900
            }
        )

        page = await context.new_page()

        try:

            print("Opening BLS website...")

            await page.goto(
                BLS_URL,
                wait_until="domcontentloaded",
                timeout=60000
            )

            await page.wait_for_timeout(3000)

            print("BLS website accessed.")

            challenges = await check_security(page)

            if challenges:

                stop(
                    "SECURITY WARNING",
                    "BLS displayed a security or verification challenge."
                )

            await login_if_needed(page)

            await open_appointment(page)

            await check_slots(page)

            print("================================")
            print("Monitoring run completed.")
            print("================================")

        finally:

            await browser.close()


# ==========================================
# PROGRAM ENTRY POINT
# ==========================================

if __name__ == "__main__":

    try:

        asyncio.run(main())

    except MonitorStop as error:

        print(
            "Current monitoring run stopped:",
            error
        )

        sys.exit(1)

    except Exception as error:

        print(
            "Unexpected monitoring error:",
            type(error).__name__,
            str(error)
        )

        notify(
            "MONITORING ERROR",
            f"Unexpected error: "
            f"{type(error).__name__}: {error}"
        )

        raise
