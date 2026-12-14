from flask import Flask, Response, current_app, g
from pydantic import ValidationError
from werkzeug.exceptions import BadRequest, HTTPException


def _body(
    status: str,
    response_code: str,
    message: str,
    data: dict | None,
    transaction_id: int | None = None,
    reference_id: str | None = None,
) -> dict:
    return {
        "request_id": g.request_id,
        # Only payout replies fill in these two. Every response has the same fields.
        "transaction_id": transaction_id,
        "reference_id": reference_id,
        "status": status,
        "response_code": response_code,
        "message": message,
        "data": data,
    }


def success(
    message: str,
    data: dict | None = None,
    http_status: int = 200,
    *,
    status: str = "SUCCESS",
    transaction_id: int | None = None,
    reference_id: str | None = None,
) -> tuple[dict, int]:
    """status is the request's result, or for a payout the payout's own status."""
    return _body(status, "OK", message, data, transaction_id, reference_id), http_status


def _http_error(error: HTTPException) -> Response:
    # Flask sends unexpected exceptions here too, as a 500 with a message that gives nothing away.
    code = error.name.upper().replace(" ", "_")
    # Reuse the error's own response, because it can carry headers such as Allow on a 405.
    response = error.get_response()
    response.data = current_app.json.dumps(_body("FAILURE", code, error.description, None))
    response.content_type = "application/json"
    return response


def _invalid_input(error: ValidationError) -> Response:
    # Names the bad fields but never repeats their values, which could be secret.
    problems = [f"{'.'.join(map(str, e['loc'])) or 'body'}: {e['msg']}" for e in error.errors()]
    return _http_error(BadRequest("; ".join(problems)))


def register_error_handlers(app: Flask) -> None:
    app.register_error_handler(HTTPException, _http_error)
    app.register_error_handler(ValidationError, _invalid_input)
