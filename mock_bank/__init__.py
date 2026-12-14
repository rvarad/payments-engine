"""A stand-in for the partner bank. It shares no code with the platform, as a real bank wouldn't."""

import hashlib
import hmac
import json
import os
import secrets
import threading
import time
import uuid

import httpx
from flask import Flask, abort, request

# Seconds to wait before each send: the first send, then five retries.
SEND_DELAYS = (0, 1, 2, 4, 8, 16)
CREDIT_PATH = "/bank/callbacks/va-credit"
TRANSFER_PATH = "/bank/callbacks/transfer-status"
# Seconds the bank takes to finish a transfer it accepted.
PROCESSING_SECONDS = 2

# Test account numbers and UPI IDs that make the bank misbehave on purpose.
REJECT = {"999999990001", "reject@mock"}
FAIL_LATER = {"999999990002", "faillater@mock"}
# The bank makes the transfer, but never answers the request and never calls back.
NO_ANSWER = {"999999990003", "noanswer@mock"}


def start_in_background(work, *args) -> None:
    """Run work on its own thread. Tests replace this to run it when they choose."""
    threading.Thread(target=work, args=args, daemon=True).start()


def create_app() -> Flask:
    app = Flask(__name__)
    engine_url = os.environ["ENGINE_URL"]
    secret = os.environ["BANK_CALLBACK_SECRET"].encode()
    # shortcut: kept in memory, so a restart forgets them and only one process may run. Use a
    # table when the bank must remember its transfers.
    sent_events: dict[str, dict] = {}
    # One entry per transfer reference, so a reference is paid once however often it's sent.
    transfers: dict[str, dict] = {}
    transfers_lock = threading.Lock()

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

    def send_event(path: str, event: dict) -> bool:
        """Send the callback until the platform answers with a 2xx, or the retries run out."""
        for delay in SEND_DELAYS:
            time.sleep(delay)
            response = call_engine(path, event)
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
        return {"result": "ACCEPTED", "event": event, "callback_delivered": send_event(CREDIT_PATH, event)}

    @app.post("/simulate/events/<event_id>/resend")
    def resend(event_id: str):
        """Send the same event again, the way a bank sometimes does by mistake."""
        if event_id not in sent_events:
            abort(404)
        event = sent_events[event_id]
        return {"event": event, "callback_delivered": send_event(CREDIT_PATH, event)}

    @app.post("/transfers")
    def transfer():
        """The platform asks the bank to pay a beneficiary."""
        # shortcut: no signature on calls from the platform. The bank listens only on this
        # machine; sign these calls too before the bank is reachable from anywhere else.
        body = request.get_json(force=True)
        reference = body["reference"]
        destination = body.get("account_number") or body.get("upi_id")
        with transfers_lock:
            started = reference not in transfers
            if started:
                transfers[reference] = {
                    "reference": reference,
                    "amount_paise": body["amount_paise"],
                    "status": "REJECTED" if destination in REJECT else "PROCESSING",
                    "utr": None,
                    "reason": "The beneficiary bank refused the account." if destination in REJECT else None,
                    "fails": destination in FAIL_LATER,
                    "silent": destination in NO_ANSWER,
                    "requests": 0,
                }
            record = transfers[reference]
            record["requests"] += 1
        if started and record["status"] == "PROCESSING":
            start_in_background(finish_transfer, reference)
        if record["silent"]:
            abort(504)
        if record["status"] == "REJECTED":
            return {"result": "REJECTED", "reason": record["reason"]}
        return {"result": "ACCEPTED"}

    def finish_transfer(reference: str) -> None:
        time.sleep(PROCESSING_SECONDS)
        with transfers_lock:
            record = transfers[reference]
            if record["fails"]:
                record.update(status="FAILED", reason="The beneficiary account is closed.")
            else:
                record.update(status="SUCCESS", utr=f"{secrets.randbelow(10**12):012d}")
        if not record["silent"]:
            event = {
                "event_id": f"ev_{uuid.uuid4().hex}",
                "reference": reference,
                "status": record["status"],
                "utr": record["utr"],
                "reason": record["reason"],
            }
            send_event(TRANSFER_PATH, event)

    @app.get("/transfers/<reference>")
    def transfer_status(reference: str):
        """The platform asks what happened to a transfer. NOT_FOUND means the bank never got it."""
        record = transfers.get(reference)
        if record is None:
            return {"reference": reference, "status": "NOT_FOUND", "utr": None, "reason": None}
        return {key: record[key] for key in ("reference", "status", "utr", "reason")}

    @app.get("/simulate/transfers/<reference>")
    def transfer_record(reference: str):
        """Everything the bank knows about a transfer, including how often it was asked for it."""
        if reference not in transfers:
            abort(404)
        return transfers[reference]

    return app
