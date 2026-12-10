"""A stand-in for the partner bank. It shares no code with the platform, as a real bank wouldn't."""

import hashlib
import hmac
import json
import os
import secrets
import time
import uuid

import httpx
from flask import Flask, abort, request

# Seconds to wait before each send: the first send, then five retries.
SEND_DELAYS = (0, 1, 2, 4, 8, 16)


def create_app() -> Flask:
    app = Flask(__name__)
    engine_url = os.environ["ENGINE_URL"]
    secret = os.environ["BANK_CALLBACK_SECRET"].encode()
    # shortcut: kept in memory, so a restart forgets them and only one process may run. Use a
    # table when the bank must remember its transfers.
    sent_events: dict[str, dict] = {}

    def call_engine(path: str, payload: dict) -> httpx.Response | None:
        """Send one signed request. Returns None if there is no answer."""
        body = json.dumps(payload).encode()
        # Signed on every send, because the platform refuses a timestamp older than 5 minutes.
        timestamp = str(int(time.time()))
        signature = hmac.new(secret, f"{timestamp}.".encode() + body, hashlib.sha256).hexdigest()
        headers = {"X-Bank-Timestamp": timestamp, "X-Bank-Signature": signature}
        try:
            return httpx.post(engine_url + path, content=body, headers=headers, timeout=5)
        except httpx.TransportError:
            return None

    def send_credit(event: dict) -> bool:
        """Send the callback until the platform answers with a 2xx, or the retries run out."""
        for delay in SEND_DELAYS:
            time.sleep(delay)
            response = call_engine("/bank/callbacks/va-credit", event)
            if response is not None and response.is_success:
                return True
            answer = response.status_code if response is not None else "no answer"
            app.logger.warning("Callback %s was not accepted: %s", event["event_id"], answer)
        return False

    @app.post("/simulate/va-credit")
    def va_credit():
        """Somebody sends money to a virtual account number."""
        transfer = request.get_json(force=True)
        number = transfer["virtual_account_number"]

        check = call_engine("/bank/va-check", {"virtual_account_number": number})
        if check is None or not check.is_success:
            return {"result": "RETURNED", "reason": "The virtual account check did not answer."}
        if not check.json()["data"]["accept"]:
            return {"result": "RETURNED", "reason": "Nobody has this virtual account number."}

        event = {
            "event_id": f"ev_{uuid.uuid4().hex}",
            "virtual_account_number": number,
            "amount_paise": transfer["amount_paise"],
            "bank_reference_number": f"{secrets.randbelow(10**12):012d}",
        }
        sent_events[event["event_id"]] = event
        return {"result": "ACCEPTED", "event": event, "callback_delivered": send_credit(event)}

    @app.post("/simulate/events/<event_id>/resend")
    def resend(event_id: str):
        """Send the same event again, the way a bank sometimes does by mistake."""
        if event_id not in sent_events:
            abort(404)
        event = sent_events[event_id]
        return {"event": event, "callback_delivered": send_credit(event)}

    return app
