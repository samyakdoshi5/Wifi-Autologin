import os
import subprocess
import threading
from datetime import datetime
import requests
from selenium import webdriver
from selenium.common.exceptions import TimeoutException, WebDriverException
from selenium.webdriver.chrome.service import Service
from selenium.webdriver.common.by import By
from selenium.webdriver.support import expected_conditions as EC
from selenium.webdriver.support.ui import WebDriverWait
from urllib3.exceptions import ReadTimeoutError

try:
    import pystray
    from PIL import Image, ImageDraw
except ImportError:
    pystray = None
    Image = None
    ImageDraw = None

# ===================== USER CONFIG =====================
SSID = "G-VIT"
PROTECTED_SSIDS = {"Nothing Phone(2)"}
USERNAME = os.getenv("WIFI_AUTOLOGIN_USERNAME", "23BME0129")
PASSWORD = os.getenv("WIFI_AUTOLOGIN_PASSWORD", "qpqp")

# Optional manual fallback. Leave unset to let Selenium Manager pick the right driver.
CHROMEDRIVER_PATH = os.getenv("CHROMEDRIVER_PATH", "").strip()
CAPTIVE_PORTAL_HOST = os.getenv("WIFI_AUTOLOGIN_PORTAL_HOST", "phc.prontonetworks.com")
# Leave unset by default: the portal hostname may resolve to a currently
# unreachable address, and the Wi-Fi gateway can differ between networks.
CAPTIVE_PORTAL_IP = os.getenv("WIFI_AUTOLOGIN_PORTAL_IP", "").strip()

LOGIN_URL = (
    "http://phc.prontonetworks.com/cgi-bin/authlogin?URI=http://www.msftconnecttest.com/redirect"
)
LOGIN_URLS = [
    url.strip()
    for url in os.getenv(
        "WIFI_AUTOLOGIN_LOGIN_URLS",
        ";".join(
            [
                LOGIN_URL,
                "http://phc.prontonetworks.com/cgi-bin/authlogin?URI=http://172.16.160.1/",
                "http://172.16.160.1/cgi-bin/authlogin?URI=http://172.16.160.1/",
                "http://172.16.160.1/",
            ]
        ),
    ).split(";")
    if url.strip()
]

START_TIME = "05:30"  # 24h format
STOP_TIME = "00:15"
CHECK_INTERVAL = 30  # seconds
WIFI_CONNECT_TIMEOUT = 45  # seconds to wait for Windows to join the target SSID
PAGE_LOAD_TIMEOUT = int(os.getenv("WIFI_AUTOLOGIN_PAGE_LOAD_TIMEOUT", "25"))
# ======================================================

APP_DIR = os.path.dirname(os.path.abspath(__file__))
STOP_EVENT = threading.Event()
RUN_NOW_EVENT = threading.Event()
AUTOLOGIN_ENABLED = threading.Event()
STATE_LOCK = threading.Lock()
STATE = {
    "status": "Starting",
    "last_check": "Never",
    "last_login": "Never",
}
AUTOLOGIN_ENABLED.set()


def set_status(status):
    with STATE_LOCK:
        STATE["status"] = status
        STATE["last_check"] = datetime.now().strftime("%H:%M:%S")
    print(status)


def set_last_login():
    with STATE_LOCK:
        STATE["last_login"] = datetime.now().strftime("%H:%M:%S")


def wait_for_stop(seconds):
    return STOP_EVENT.wait(seconds)


def autologin_enabled(_item=None):
    return AUTOLOGIN_ENABLED.is_set()


def within_allowed_time():
    now = datetime.now().time()
    start = datetime.strptime(START_TIME, "%H:%M").time()
    stop = datetime.strptime(STOP_TIME, "%H:%M").time()
    if start <= stop:
        return start <= now <= stop
    return now >= start or now <= stop


def internet_available():
    try:
        response = requests.get(
            "http://clients3.google.com/generate_204",
            timeout=5,
            allow_redirects=False,
        )
        return response.status_code == 204
    except requests.RequestException:
        return False


def current_wifi_ssid():
    try:
        result = subprocess.run(
            ["netsh", "wlan", "show", "interfaces"],
            capture_output=True,
            text=True,
            shell=True,
        )
    except OSError:
        return None

    if result.returncode != 0:
        return None

    for line in result.stdout.splitlines():
        key, separator, value = line.partition(":")
        if separator and key.strip().lower() == "ssid":
            return value.strip()

    return None


def on_protected_ssid():
    return current_wifi_ssid() in PROTECTED_SSIDS


def disconnect_wifi():
    set_status("Disconnecting from Wi-Fi")
    subprocess.run(
        ["netsh", "wlan", "disconnect"],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        shell=True,
    )


def connect_wifi():
    set_status(f"Connecting to SSID: {SSID}")
    subprocess.run(
        [
            "netsh",
            "wlan",
            "connect",
            f"name={SSID}",
            f"ssid={SSID}",
        ],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        shell=True,
    )


def reconnect_wifi():
    disconnect_wifi()
    wait_for_stop(3)  # let Windows fully detach
    connect_wifi()


def wait_for_target_ssid(timeout=WIFI_CONNECT_TIMEOUT):
    """Wait until Windows reports that the target Wi-Fi network is connected."""
    deadline = datetime.now().timestamp() + timeout
    while not STOP_EVENT.is_set() and datetime.now().timestamp() < deadline:
        if current_wifi_ssid() == SSID:
            return True
        if wait_for_stop(2):
            return False
    return current_wifi_ssid() == SSID


def build_chrome_driver(options):
    """
    Prefer a local driver when available because captive Wi-Fi often blocks Selenium
    Manager's metadata lookup. Fall back to Selenium Manager if the local driver is
    missing or incompatible with the installed browser.
    """
    fallback_path = os.path.join(APP_DIR, "chromedriver-win64", "chromedriver.exe")
    try:
        if CHROMEDRIVER_PATH:
            set_status(f"Trying manual ChromeDriver: {CHROMEDRIVER_PATH}")
            return webdriver.Chrome(service=Service(CHROMEDRIVER_PATH), options=options)

        if os.path.exists(fallback_path):
            set_status(f"Using bundled ChromeDriver: {fallback_path}")
            return webdriver.Chrome(service=Service(fallback_path), options=options)
    except WebDriverException as first_error:
        if CHROMEDRIVER_PATH:
            raise

        set_status("Bundled ChromeDriver failed, trying Selenium Manager")
        try:
            return webdriver.Chrome(options=options)
        except WebDriverException:
            raise first_error

    set_status("Using Selenium Manager for ChromeDriver")
    return webdriver.Chrome(options=options)


def short_webdriver_error(error):
    return str(error).splitlines()[0]


def open_first_working_login_url(driver):
    last_error = None
    for url in LOGIN_URLS:
        try:
            set_status(f"Opening captive portal: {url}")
            driver.get(url)
            return url
        except TimeoutException as error:
            last_error = error
            set_status("Portal page load timed out - using partially loaded page")
            try:
                driver.execute_script("window.stop();")
            except WebDriverException:
                pass
            return url
        except ReadTimeoutError as error:
            last_error = error
            set_status(f"Portal URL timed out: {short_webdriver_error(error)}")
        except WebDriverException as error:
            last_error = error
            set_status(f"Portal URL failed: {short_webdriver_error(error)}")

    if last_error is not None:
        raise last_error

    raise WebDriverException("No captive portal login URLs configured")


def handle_certificate_warning(driver):
    """Try to continue through Chromium's certificate warning if it appears."""
    try:
        WebDriverWait(driver, 3).until(
            lambda browser: "privacy-error" in (browser.page_source or "")
            or browser.find_elements(By.ID, "details-button")
        )
    except TimeoutException:
        return

    try:
        details = driver.find_elements(By.ID, "details-button")
        if details:
            details[0].click()
        proceed = WebDriverWait(driver, 3).until(
            EC.element_to_be_clickable((By.ID, "proceed-link"))
        )
        proceed.click()
        set_status("Passed captive portal certificate warning")
    except (TimeoutException, WebDriverException):
        # Chrome's ignore-certificate-errors option below usually handles this;
        # if the interstitial is still present, let the normal form wait report it.
        set_status("Certificate warning could not be dismissed automatically")


def captive_login_selenium():
    set_status("Launching browser for captive login")
    options = webdriver.ChromeOptions()
    options.add_argument("--disable-notifications")
    options.add_argument("--disable-infobars")
    options.add_argument("--ignore-certificate-errors")
    options.add_argument("--allow-insecure-localhost")
    # Keep the window visible so the user can see and complete any portal
    # challenge that cannot be handled by the form automation.
    if CAPTIVE_PORTAL_HOST and CAPTIVE_PORTAL_IP:
        options.add_argument(
            f"--host-resolver-rules=MAP {CAPTIVE_PORTAL_HOST} {CAPTIVE_PORTAL_IP}"
        )
    options.add_experimental_option("excludeSwitches", ["enable-automation"])
    options.add_experimental_option("useAutomationExtension", False)

    driver = None
    try:
        driver = build_chrome_driver(options)
        driver.set_page_load_timeout(PAGE_LOAD_TIMEOUT)
        wait = WebDriverWait(driver, 15)

        open_first_working_login_url(driver)
        handle_certificate_warning(driver)

        # Close modal popup (HTML-based, not alert).
        try:
            wait.until(EC.element_to_be_clickable((By.CLASS_NAME, "close-btn"))).click()
            set_status("Modal closed")
        except TimeoutException:
            set_status("No modal detected")

        wait.until(EC.presence_of_element_located((By.ID, "userId"))).send_keys(USERNAME)
        wait.until(EC.presence_of_element_located((By.ID, "password"))).send_keys(PASSWORD)

        wait.until(EC.element_to_be_clickable((By.XPATH, "//button[@type='submit']"))).click()
        wait_for_stop(5)

        if "logout" in driver.page_source.lower():
            set_status("Captive portal login successful")
        else:
            set_status("Login attempted - portal may already be authenticated")
        set_last_login()
    except (WebDriverException, ReadTimeoutError) as error:
        set_status(f"Selenium error: {short_webdriver_error(error)}")
    finally:
        if driver is not None:
            try:
                driver.quit()
            except WebDriverException:
                pass


def check_connection_once(force_login=False):
    if not within_allowed_time() and not force_login:
        set_status("Outside allowed time window")
        return
    if on_protected_ssid():
        set_status("Connected to protected SSID - leaving Wi-Fi unchanged")
        return

    if internet_available() and not force_login:
        set_status("Internet OK")
        return

    if current_wifi_ssid() == SSID:
        set_status(f"No internet on {SSID} - starting captive login")
        captive_login_selenium()
        return

    set_status(f"No internet and not connected to {SSID} - reconnecting Wi-Fi")
    reconnect_wifi()
    if not wait_for_target_ssid():
        if STOP_EVENT.is_set():
            return
        set_status(f"Could not connect to {SSID} - skipping captive login")
        return

    if internet_available() and not force_login:
        set_status("Internet restored after reconnect")
    else:
        set_status("Still blocked - starting captive login")
        captive_login_selenium()


def run_check_connection_once(**kwargs):
    try:
        check_connection_once(**kwargs)
    except Exception as error:
        set_status(f"Auto-login check failed: {short_webdriver_error(error)}")


def main():
    set_status("Wi-Fi auto-login daemon started")
    try:
        while not STOP_EVENT.is_set():
            if not autologin_enabled():
                set_status("Auto-login disabled")
                RUN_NOW_EVENT.wait(60)
                RUN_NOW_EVENT.clear()
                continue

            run_check_connection_once()
            wait_seconds = 60 if not within_allowed_time() else CHECK_INTERVAL

            if RUN_NOW_EVENT.wait(wait_seconds):
                RUN_NOW_EVENT.clear()
    except KeyboardInterrupt:
        STOP_EVENT.set()
        set_status("Wi-Fi auto-login daemon stopped (Ctrl+C)")


def create_tray_icon():
    image = Image.new("RGBA", (64, 64), (25, 117, 210, 255))
    draw = ImageDraw.Draw(image)
    draw.rounded_rectangle((8, 12, 56, 52), radius=12, fill=(255, 255, 255, 255))
    draw.arc((18, 22, 46, 50), start=205, end=335, fill=(25, 117, 210, 255), width=5)
    draw.arc((24, 30, 40, 46), start=205, end=335, fill=(25, 117, 210, 255), width=4)
    draw.ellipse((29, 42, 35, 48), fill=(25, 117, 210, 255))
    return image


def tray_status_text(_item):
    with STATE_LOCK:
        return (
            f"Status: {STATE['status']} | "
            f"Last check: {STATE['last_check']} | "
            f"Last login: {STATE['last_login']}"
        )


def tray_check_now(_icon, _item):
    RUN_NOW_EVENT.set()


def tray_toggle_enabled(_icon, _item):
    if autologin_enabled():
        AUTOLOGIN_ENABLED.clear()
        RUN_NOW_EVENT.set()
        set_status("Auto-login disabled")
    else:
        AUTOLOGIN_ENABLED.set()
        RUN_NOW_EVENT.set()
        set_status("Auto-login enabled")


def tray_reconnect_now(_icon, _item):
    threading.Thread(
        target=run_check_connection_once,
        kwargs={"force_login": True},
        daemon=True,
    ).start()


def tray_quit(icon, _item):
    STOP_EVENT.set()
    RUN_NOW_EVENT.set()
    icon.stop()


def run_with_tray():
    worker = threading.Thread(target=main, daemon=True)
    worker.start()
    icon = pystray.Icon(
        "wifi-autologin",
        create_tray_icon(),
        "Wi-Fi Auto Login",
        menu=pystray.Menu(
            pystray.MenuItem(tray_status_text, None, enabled=False),
            pystray.MenuItem("Enabled", tray_toggle_enabled, checked=autologin_enabled),
            pystray.MenuItem("Check now", tray_check_now, enabled=autologin_enabled),
            pystray.MenuItem(
                "Reconnect and login now",
                tray_reconnect_now,
                enabled=autologin_enabled,
            ),
            pystray.MenuItem("Quit", tray_quit),
        ),
    )
    icon.run()
    STOP_EVENT.set()


if __name__ == "__main__":
    if pystray is None:
        print("Tray mode requires pystray and pillow.")
        print("Install dependencies with: python -m pip install -r requirements.txt")
        main()
    else:
        run_with_tray()
