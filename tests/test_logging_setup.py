import json
import logging

from app.logging_setup import JsonFormatter


def make_record(msg, fields=None):
    record = logging.LogRecord("app.test", logging.INFO, __file__, 1, msg, None, None)
    if fields is not None:
        record.fields = fields
    return record


def test_log_is_single_line_json_with_fields():
    line = JsonFormatter().format(make_record("webhook accepted", {"targets": 2, "alertname": "HighCPU"}))

    assert "\n" not in line
    entry = json.loads(line)
    assert entry["level"] == "INFO"
    assert entry["msg"] == "webhook accepted"
    assert entry["targets"] == 2
    assert entry["alertname"] == "HighCPU"


def test_korean_is_kept_readable():
    line = JsonFormatter().format(make_record("분석 시작"))

    assert "분석 시작" in line
