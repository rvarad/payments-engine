"""Sends payouts to the bank. Runs as its own process: python -m payments_engine.worker"""

import logging
import os
import time

import httpx
from sqlalchemy import Engine, Row, create_engine, text

from payments_engine import crypto
from payments_engine.logs import configure_logs
from payments_engine.payouts import change_status

log = logging.getLogger(__name__)

# Seconds to wait for the bank. A slower answer counts as no answer.
BANK_TIMEOUT = 10
# Seconds after a send before the worker asks the bank what happened to the payout. Each later
# inquiry waits twice as long as the one before, up to MAX_INQUIRY_WAIT.
INQUIRY_AFTER = 30
MAX_INQUIRY_WAIT = 600

PAYOUT_AND_BENEFICIARY = (
    "SELECT p.id, p.amount_paise, p.transfer_type, b.name, b.type, b.ifsc, b.destination"
    " FROM payouts p JOIN beneficiaries b ON b.id = p.beneficiary_id"
)


def send_next(engine: Engine, bank_url: str, key: bytes) -> bool:
    """Send the oldest QUEUED payout that no other worker took. Returns False if there was none."""
    # A plain read, then a claim by primary key. A locking read here (FOR UPDATE SKIP LOCKED)
    # locks every QUEUED entry of the status index and the gaps between them, so two workers
    # that then change a status deadlock on each other's gaps.
    with engine.connect() as conn:
        candidates = conn.scalars(text("SELECT id FROM payouts WHERE status = 'QUEUED' ORDER BY id LIMIT 10")).all()
    for payout_id in candidates:
        with engine.begin() as conn:
            # Only one worker's update still finds the payout QUEUED. For the others it changes nothing.
            if not change_status(conn, payout_id, "UNKNOWN"):
                continue
            _schedule_inquiry(conn, payout_id, INQUIRY_AFTER)
            payout = conn.execute(text(f"{PAYOUT_AND_BENEFICIARY} WHERE p.id = :id"), {"id": payout_id}).one()
        # Committed before the call: if the worker dies during it, the payout already says UNKNOWN,
        # and the status inquiry finds out what the bank did. It is never sent twice as new.
        _send(engine, bank_url, key, payout)
        return True
    return False


def _schedule_inquiry(conn, payout_id: int, seconds: int) -> None:
    conn.execute(
        text(
            "UPDATE payouts SET attempts = attempts + 1,"
            " next_attempt_at = NOW(6) + INTERVAL :seconds SECOND WHERE id = :id"
        ),
        {"seconds": seconds, "id": payout_id},
    )


def _send(engine: Engine, bank_url: str, key: bytes, payout: Row) -> None:
    """Ask the bank to pay. The payout ID is the bank's reference, so a resend is paid once."""
    body = {
        "reference": str(payout.id),
        "amount_paise": payout.amount_paise,
        "transfer_type": payout.transfer_type,
        "beneficiary_name": payout.name,
    }
    destination = crypto.decrypt(key, payout.destination)
    if payout.type == "UPI":
        body["upi_id"] = destination
    else:
        body.update(account_number=destination, ifsc=payout.ifsc)

    try:
        response = httpx.post(f"{bank_url}/transfers", json=body, timeout=BANK_TIMEOUT)
        answer = response.json()["result"] if response.is_success else None
    except (httpx.TransportError, ValueError, KeyError):
        answer = None

    with engine.begin() as conn:
        if answer == "ACCEPTED":
            change_status(conn, payout.id, "SUBMITTED")
        elif answer == "REJECTED":
            change_status(conn, payout.id, "FAILURE", reason=response.json().get("reason"))
        else:
            log.warning("Payout %s: no answer from the bank, so it stays UNKNOWN", payout.id)
            return
    log.info("Payout %s: the bank answered %s", payout.id, answer)


def check_next(engine: Engine, bank_url: str, key: bytes) -> bool:
    """Ask the bank about one payout whose inquiry is due. Returns False if none was due."""
    with engine.connect() as conn:
        candidates = conn.scalars(
            text(
                "SELECT id FROM payouts WHERE status IN ('UNKNOWN', 'SUBMITTED') AND next_attempt_at <= NOW(6)"
                " ORDER BY next_attempt_at LIMIT 10"
            )
        ).all()
    for payout_id in candidates:
        with engine.begin() as conn:
            # The claim: only one worker's update still finds the inquiry due. It also sets the
            # next one, so a worker that dies during the call leaves the payout to be asked again.
            # MySQL applies the assignments in order, so the wait uses the new attempts.
            claimed = conn.execute(
                text(
                    "UPDATE payouts SET attempts = attempts + 1, next_attempt_at = NOW(6) + INTERVAL"
                    " LEAST(:first * POW(2, attempts - 1), :max) SECOND"
                    " WHERE id = :id AND status IN ('UNKNOWN', 'SUBMITTED') AND next_attempt_at <= NOW(6)"
                ),
                {"first": INQUIRY_AFTER, "max": MAX_INQUIRY_WAIT, "id": payout_id},
            ).rowcount
            if not claimed:
                continue
            payout = conn.execute(text(f"{PAYOUT_AND_BENEFICIARY} WHERE p.id = :id"), {"id": payout_id}).one()
        _inquire(engine, bank_url, key, payout)
        return True
    return False


def _inquire(engine: Engine, bank_url: str, key: bytes, payout: Row) -> None:
    try:
        response = httpx.get(f"{bank_url}/transfers/{payout.id}", timeout=BANK_TIMEOUT)
        answer = response.json() if response.is_success else None
    except (httpx.TransportError, ValueError):
        answer = None
    bank_status = answer.get("status") if answer else None

    if bank_status == "NOT_FOUND":
        # The bank never got it. The same reference again is safe: the bank pays a reference once.
        log.warning("Payout %s: the bank never got it, so it is sent again", payout.id)
        _send(engine, bank_url, key, payout)
        return
    with engine.begin() as conn:
        if bank_status == "SUCCESS":
            change_status(conn, payout.id, "SUCCESS", utr=answer["utr"])
        # REJECTED: the bank refused it when it was sent, but that answer never reached us.
        elif bank_status in ("FAILED", "REJECTED"):
            change_status(conn, payout.id, "FAILURE", reason=answer.get("reason"))
    # PROCESSING or no answer: nothing to do. The claim already set when to ask again.
    log.info("Payout %s: the bank says %s", payout.id, bank_status or "nothing")


def main() -> None:
    configure_logs()
    engine = create_engine(os.environ["DATABASE_URL"], pool_pre_ping=True)
    bank_url = os.environ["BANK_URL"]
    key = crypto.load_key(os.environ["ENCRYPTION_KEY"])
    log.info("Worker started")
    while True:
        # Both every time, so a long queue of new payouts never starves the inquiries.
        sent = send_next(engine, bank_url, key)
        checked = check_next(engine, bank_url, key)
        if not (sent or checked):
            time.sleep(1)


if __name__ == "__main__":
    main()
