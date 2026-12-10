import io
import json
import logging

import pytest

from payments_engine.logs import JsonFormatter


@pytest.fixture
def log_lines(app):
    stream = io.StringIO()
    handler = logging.StreamHandler(stream)
    handler.setFormatter(JsonFormatter())
    logging.getLogger().addHandler(handler)
    yield lambda: [json.loads(line) for line in stream.getvalue().splitlines()]
    logging.getLogger().removeHandler(handler)


def test_unknown_path_returns_the_shared_format_and_logs_the_same_request_id(client, log_lines):
    response = client.get("/nope")

    assert response.status_code == 404
    body = response.get_json()
    assert set(body) == {
        "request_id",
        "transaction_id",
        "reference_id",
        "status",
        "response_code",
        "message",
        "data",
    }
    assert (body["status"], body["response_code"]) == ("FAILURE", "NOT_FOUND")
    [line] = [x for x in log_lines() if x["message"] == "GET /nope 404"]
    assert line["request_id"] == body["request_id"]


def test_an_unexpected_error_returns_500_without_details_and_logs_them(app, client, log_lines, monkeypatch):
    def boom():
        raise RuntimeError("secret detail")

    monkeypatch.setitem(app.view_functions, "healthz", boom)
    response = client.get("/healthz")

    assert response.status_code == 500
    assert response.get_json()["response_code"] == "INTERNAL_SERVER_ERROR"
    assert "secret detail" not in response.text
    [line] = [x for x in log_lines() if "secret detail" in x.get("exception", "")]
    assert line["request_id"] == response.get_json()["request_id"]


def test_a_405_keeps_its_allow_header(client):
    response = client.post("/healthz")
    assert response.get_json()["response_code"] == "METHOD_NOT_ALLOWED"
    assert "GET" in response.headers["Allow"]
