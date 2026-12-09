import json
import logging

from app.logging_setup import JsonFormatter, configure_logging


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


def test_library_info_logs_are_quiet():
    configure_logging("INFO")

    # httpx가 요청마다 남기는 INFO 로그는 버리고, 경고 이상은 남긴다
    assert not logging.getLogger("httpx").isEnabledFor(logging.INFO)
    assert logging.getLogger("httpx").isEnabledFor(logging.WARNING)
    assert logging.getLogger("app.pipeline").isEnabledFor(logging.INFO)


def test_access_log_is_off_but_uvicorn_errors_remain():
    configure_logging("INFO")

    # 요청마다 남는 접속 로그는 끄고, 서버 시작·오류 로그는 남긴다
    assert not logging.getLogger("uvicorn.access").isEnabledFor(logging.INFO)
    assert logging.getLogger("uvicorn.error").isEnabledFor(logging.INFO)


def test_korean_is_kept_readable():
    line = JsonFormatter().format(make_record("분석 시작"))

    assert "분석 시작" in line
