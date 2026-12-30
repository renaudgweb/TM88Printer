#!/usr/bin/env python3
"""Watch the printer status (print_server.py) and send alerts to Telegram.

Check the Telegram settings with: python3 tm88_monitor.py --test
"""
import re
import sys
from collections.abc import Callable
from configparser import ConfigParser
from dataclasses import dataclass
from pathlib import Path
from time import localtime, monotonic, sleep, strftime

import requests

config = ConfigParser(interpolation=None)
config.read(Path(__file__).resolve().parent.parent / "config" / "config.ini")


def setting(key):
    return config.get("Telegram_api", key, fallback="").strip()


def chat_ids(key):
    return [int(i) for i in re.split(r"[,\s]+", setting(key)) if i]


TELEGRAM_BOT_TOKEN = setting("TELEGRAM_BOT_TOKEN")
# Alerts go to ALERT_CHAT_IDS (users or groups), or else privately to the bot users.
ALERT_CHAT_IDS = chat_ids("ALERT_CHAT_IDS") or chat_ids("ALLOWED_USER_IDS")
PRINTER_URL = "http://localhost:5000"
POLL_INTERVAL = 5  # seconds between two printer status reads
RETRY_DELAY = 60  # seconds before trying again to send an undelivered alert


def log(message):
    print(message, "-", strftime("%d-%m-%y %H:%M:%S", localtime()), flush=True)


def telegram_configured():
    return bool(TELEGRAM_BOT_TOKEN and ALERT_CHAT_IDS)


def send_telegram(text):
    """Send text to every alert chat. True if at least one chat got it, or if Telegram
    is not configured (the text is then only logged)."""
    log(text)
    if not telegram_configured():
        return True
    delivered = False
    for chat_id in ALERT_CHAT_IDS:
        try:
            response = requests.post(
                f"https://api.telegram.org/bot{TELEGRAM_BOT_TOKEN}/sendMessage",
                json={"chat_id": chat_id, "text": text},
                timeout=15,
            )
        except requests.RequestException as e:
            # Only the class name: the exception text contains the URL, hence the bot token.
            log(f"Telegram unreachable for chat {chat_id} ({type(e).__name__})")
            continue
        if response.ok:
            delivered = True
        else:  # e.g. 403 "bot was blocked by the user", 400 "chat not found", 429 "retry after"
            log(f"Telegram refused the message for chat {chat_id}: {response.status_code} {response.text.strip()}")
    return delivered


@dataclass
class Check:
    active: Callable[[dict | None], bool | None]  # printer status -> active, None = unknown
    alert: str
    reminder: int  # seconds between two alerts while it stays active
    resolved: str
    grace: int = 0  # seconds it must stay active before the first alert


def printer_flag(name):
    """A status flag of the connected printer, unknown when it is not connected (stale status)."""
    def active(printer):
        if not (printer and printer.get("address")):
            return None
        return bool((printer.get("status") or {}).get(name))
    return active


# One entry per surveillance.
CHECKS = {
    "cover_open": Check(
        printer_flag("cover_open"),
        "🙀️ 🔓  Capot ouvert ! 😿️ rappel dans 2 minutes si capot non fermé", 120,
        "😺️ 🔒 Capot refermé",
    ),
    "no_paper": Check(
        printer_flag("no_paper"),
        "🙀️ 🧻 Plus de papier ! 😿️ rappel dans 15 minutes si rouleau non changé", 900,
        "😺️ 🧻 Papier remis",
    ),
    "paper_low": Check(
        printer_flag("paper_low"),
        "🙀️ 🧻 Bientôt plus de papier ! 😿️ rappel dans 6 heures si rouleau non changé", 6 * 3600,
        "😺️ 🧻 Rouleau de nouveau plein",
    ),
    "error": Check(
        printer_flag("error"),
        "🙀️ ⚠️ L'imprimante signale une erreur (voyant ERROR : massicot, surchauffe...) ! "
        "😿️ rappel dans 15 minutes si non résolue", 900,
        "😺️ ⚠️ Erreur de l'imprimante résolue",
    ),
    "server": Check(
        lambda printer: printer is None,
        "🙀️ 🖨️ Serveur d'impression injoignable ! 😿️ rappel dans 15 minutes si non rétabli", 900,
        "😺️ 🖨️ Serveur d'impression de nouveau joignable",
        grace=120,
    ),
}


def run_checks(printer, now, state):
    """Send the alerts, reminders and recoveries due at `now` (seconds).
    state[name] = {"next": when the next alert is due, "alerted": whether one was delivered}."""
    for name, check in CHECKS.items():
        active = check.active(printer)
        if active is None:
            continue
        current = state.get(name)
        if active:
            if current is None:
                current = state[name] = {"next": now + check.grace, "alerted": False}
            if now >= current["next"]:
                if send_telegram(check.alert):
                    current["alerted"] = True
                    current["next"] = now + check.reminder
                else:
                    current["next"] = now + RETRY_DELAY
        elif current is not None:
            del state[name]
            if current["alerted"]:
                send_telegram(check.resolved)


def read_printer():
    try:
        return requests.get(PRINTER_URL, timeout=10).json()
    except (requests.RequestException, ValueError):
        return None


def describe(printer):
    if printer is None:
        return "print server unreachable"
    if not printer.get("address"):
        return "TM88Printer 🙀️ not connected"
    return "TM88Printer 😺️ ✔️ ready" if printer.get("ready") else "TM88Printer 😿️ not ready"


def main():
    if not telegram_configured():
        log("Telegram is not configured (TELEGRAM_BOT_TOKEN and ALERT_CHAT_IDS or ALLOWED_USER_IDS): "
            "alerts are only logged")
    state, last_description = {}, None
    while True:
        printer = read_printer()
        description = describe(printer)
        if description != last_description:
            log(description)
            last_description = description
        run_checks(printer, monotonic(), state)
        sleep(POLL_INTERVAL)


if __name__ == "__main__":
    if sys.argv[1:] == ["--test"]:
        if not telegram_configured():
            sys.exit("Telegram is not configured: set TELEGRAM_BOT_TOKEN and ALERT_CHAT_IDS "
                     "(or ALLOWED_USER_IDS) in app/config/config.ini")
        sys.exit(0 if send_telegram("🧪 TM88Printer : test des notifications 😺️") else 1)
    main()
