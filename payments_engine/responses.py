from flask import Flask, Response, current_app, g
from pydantic import ValidationError
from werkzeug.exceptions import BadRequest, HTTPException


def _body(status: str, response_code: str, message: str, data: dict | None) -> dict:
    return {
        "request_id": g.request_id,
        # Payouts fill in these two. They are here now because every response has the same fields.
        "transaction_id": None,
        "reference_id": None,
        "status": status,
        "response_code": response_code,
        "message": message,
        "data": data,
    }


def success(message: str, data: dict | None = None, http_status: int = 200) -> tuple[dict, int]:
    return _body("SUCCESS", "OK", message, data), http_status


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
