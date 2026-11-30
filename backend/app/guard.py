# Bill Guard: scans the account again every few minutes and tells you as soon as
# something new starts costing money. AWS Budgets only warns after the bill updates,
# which can be hours later; we see the resource itself and already know its price.

import json
import os
import threading
import urllib.parse
import urllib.request
from datetime import datetime, timezone

from app import aws
from app.rules import KIND_NAMES, report
from app.settings import SETTINGS

CHECK_EVERY_MINUTES = int(os.environ.get("GUARD_MINUTES", SETTINGS["guard_minutes"]))


def compare(old_report, new_report):
    # what appeared, what went away, and how the monthly total changed between two scans
    old_items = {}
    for item in old_report["inventory"]:
        old_items[item["id"]] = item
    new_items = {}
    for item in new_report["inventory"]:
        new_items[item["id"]] = item

    added = []
    for item_id, item in new_items.items():
        if item_id not in old_items:
            added.append(item)
    removed = []
    for item_id, item in old_items.items():
        if item_id not in new_items:
            removed.append(item)

    added.sort(key=lambda x: x["monthly_cost"], reverse=True)
    change = round(new_report["monthly_total"] - old_report["monthly_total"], 2)
    return {"added": added, "removed": removed, "monthly_change": change}


def alert_text(changes, usd_to_inr):
    # one short message per new thing that costs money
    lines = []
    for item in changes["added"]:
        if item["monthly_cost"] <= 0:
            continue
        rupees = round(item["monthly_cost"] * usd_to_inr)
        name = item["name"] or item["id"]
        lines.append(f"New {KIND_NAMES[item['kind']]} {name} in {item['region']}: "
                     f"Rs {rupees} a month (${item['monthly_cost']:.2f})")
    return "\n".join(lines)


def send_telegram(text):
    # needs TELEGRAM_BOT_TOKEN and TELEGRAM_CHAT_ID; without them we only show alerts on the page
    token = os.environ.get("TELEGRAM_BOT_TOKEN")
    chat_id = os.environ.get("TELEGRAM_CHAT_ID")
    if not token or not chat_id:
        return False
    data = urllib.parse.urlencode({"chat_id": chat_id, "text": text}).encode()
    url = f"https://api.telegram.org/bot{token}/sendMessage"
    try:
        with urllib.request.urlopen(url, data=data, timeout=10) as resp:
            return json.loads(resp.read()).get("ok", False)
    except OSError:
        return False


class Guard:
    def __init__(self):
        self.running = False
        self.last_check = None
        self.last_report = None
        self.alerts = []          # newest first
        self.error = None
        self._stop = threading.Event()
        self._thread = None

    def check_once(self, session, save_scan, usd_to_inr):
        # scan, compare with the previous scan, alert if something new costs money
        scan = aws.scan_account(session)
        new_report = report(scan)
        self.last_check = datetime.now(timezone.utc)
        if self.last_report is not None:
            changes = compare(self.last_report, new_report)
            text = alert_text(changes, usd_to_inr)
            if text:
                save_scan(scan)
                sent = send_telegram(text)
                self.alerts.insert(0, {"time": self.last_check.isoformat(), "text": text, "sent": sent})
        self.last_report = new_report

    def start(self, get_session, save_scan, usd_to_inr, lock):
        if self.running:
            return
        self.running = True
        self.error = None
        self._stop.clear()

        def loop():
            while not self._stop.is_set():
                # skip this round if a manual scan or fix is running
                if lock.acquire(blocking=False):
                    try:
                        self.check_once(get_session(), save_scan, usd_to_inr)
                        self.error = None
                    except Exception as e:
                        self.error = str(e)
                    finally:
                        lock.release()
                self._stop.wait(CHECK_EVERY_MINUTES * 60)

        self._thread = threading.Thread(target=loop, daemon=True)
        self._thread.start()

    def stop(self):
        self._stop.set()
        self.running = False
        self.last_report = None

    def status(self):
        return {"running": self.running, "every_minutes": CHECK_EVERY_MINUTES,
                "last_check": self.last_check.isoformat() if self.last_check else None,
                "telegram": bool(os.environ.get("TELEGRAM_BOT_TOKEN") and os.environ.get("TELEGRAM_CHAT_ID")),
                "alerts": self.alerts[:20], "error": self.error}
