"""로그를 JSON 한 줄 형식으로 stdout에 남긴다 (지시서 4.5).

컨테이너 stdout → journald → Alloy → Loki로 수집된다. JSON이면 Grafana에서 `| json`으로 필드를 바로 꺼낼 수 있다.
로그에 시크릿이나 마스킹 전 원문 로그를 넣지 않는다.

사용법:
    logger.info("alert received", extra={"fields": {"alertname": "HighCPU", "count": 2}})
"""

import json
import logging
import sys
from datetime import UTC, datetime


class JsonFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        entry = {
            "time": datetime.fromtimestamp(record.created, tz=UTC).isoformat(timespec="milliseconds"),
            "level": record.levelname,
            "logger": record.name,
            "msg": record.getMessage(),
        }
        fields = getattr(record, "fields", None)
        if isinstance(fields, dict):
            entry.update(fields)
        if record.exc_info:
            entry["error"] = self.formatException(record.exc_info)
        # 한글이 \uXXXX로 바뀌지 않게 ensure_ascii=False
        return json.dumps(entry, ensure_ascii=False, default=str)


def configure_logging(level: str = "INFO") -> None:
    handler = logging.StreamHandler(sys.stdout)
    handler.setFormatter(JsonFormatter())

    root = logging.getLogger()
    root.handlers = [handler]
    root.setLevel(level.upper())

    # uvicorn은 자기 형식의 핸들러를 따로 달기 때문에, 떼어 내고 위 JSON 핸들러로 모은다
    for name in ("uvicorn", "uvicorn.error", "uvicorn.access"):
        uvicorn_logger = logging.getLogger(name)
        uvicorn_logger.handlers = []
        uvicorn_logger.propagate = True
    # 접속 로그(요청 1건마다 1줄)는 남기지 않는다. 헬스체크가 30초마다 /healthz를 불러 Loki에 쌓이기만 한다.
    # 웹훅 요청은 앱이 "webhook accepted" 등으로 따로 남긴다.
    # uvicorn --no-access-log만으로는 위에서 propagate를 다시 켜 효과가 없어져서 여기서 끈다
    logging.getLogger("uvicorn.access").setLevel(logging.WARNING)

    # 외부 라이브러리는 경고 이상만 남긴다.
    # httpx는 요청마다 URL을 INFO로 남겨 Loki에 쌓이는 양만 늘린다 (조회 결과는 pipeline 로그에 요약된다)
    for name in ("httpx", "httpcore", "botocore", "boto3", "urllib3"):
        logging.getLogger(name).setLevel(logging.WARNING)
