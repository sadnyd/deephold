import json
import logging

from shared.logs import JsonFormatter, configure_logging, new_request_id, request_id_var


def test_json_log_line_carries_request_id_and_fields() -> None:
    configure_logging("api")
    token = request_id_var.set("req-7")
    try:
        record = logging.LogRecord("http", logging.INFO, __file__, 1, "request", None, None)
        record.fields = {"path": "/health", "status": 200}
        line = json.loads(JsonFormatter().format(record))
    finally:
        request_id_var.reset(token)

    assert line["request_id"] == "req-7"
    assert line["service"] == "api"
    assert line["msg"] == "request"
    assert line["path"] == "/health"


def test_new_request_id_keeps_valid_and_replaces_invalid() -> None:
    assert new_request_id("abc-123") == "abc-123"
    assert new_request_id(None) != new_request_id(None)
    assert new_request_id("x" * 65) != "x" * 65
