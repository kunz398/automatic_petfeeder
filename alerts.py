"""Emails a refill reminder when the tray is down to its last meal.

One email per refill: once it's sent we stay quiet until the tray is marked as refilled
(two or more full compartments again). If sending fails it's retried on the next check.
"""

import json
import logging
import os
import threading
from pathlib import Path

import tray
from send_email import send_email

log = logging.getLogger("uvicorn.error")
STATE_FILE = tray.STATE_FILE.with_name("alerts.json")
ALERT_EMAIL = [a.strip() for a in os.environ.get("ALERT_EMAIL", "").split(",") if a.strip()]
APP_URL = os.environ.get("APP_URL", "")

_lock = threading.Lock()


def _load():
    try:
        return json.loads(STATE_FILE.read_text())
    except (OSError, ValueError):
        return {"refill_sent": False}


def _save(state):
    STATE_FILE.parent.mkdir(parents=True, exist_ok=True)
    tmp = STATE_FILE.with_suffix(".tmp")
    tmp.write_text(json.dumps(state))
    tmp.replace(STATE_FILE)


def _email(full):
    if full == 1:
        subject = "Knight's feeder: last meal left, time to refill"
        lead = "Knight's feeder is down to its <b>last compartment</b> of food."
    else:
        subject = "Knight's feeder is empty, refill now"
        lead = "Knight's feeder has <b>no food left</b>."
    link = f'<p><a href="{APP_URL}">Open the feeder app</a></p>' if APP_URL else ""
    body = (f"<p>{lead}</p><p>Please refill the tray, then tap <b>Refilled</b> in the app "
            f"so it knows the compartments are full again.</p>{link}")
    return send_email(ALERT_EMAIL, subject, body)


def check():
    """Look at the tray and send the refill email if it's due."""
    if not ALERT_EMAIL:
        return
    with _lock:
        full = tray.current()["full"]
        state = _load()
        if full >= 2:
            if state["refill_sent"]:
                _save({"refill_sent": False})
            return
        if state["refill_sent"]:
            return
        if _email(full):
            _save({"refill_sent": True})
        else:
            log.warning("Refill email not sent; will retry on the next check")


def check_soon():
    """check() in the background so a slow mail server doesn't hold up a request."""
    threading.Thread(target=check, daemon=True).start()
