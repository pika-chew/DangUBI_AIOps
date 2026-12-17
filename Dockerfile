# AI 알람 분석 에이전트 이미지
# 모니터링 VM의 Compose 스택에 ai-analyzer 서비스로 들어간다 (포트는 호스트에 열지 않음)

# ---------- 1단계: 패키지 설치 ----------
FROM python:3.12-slim AS build

# 가상환경에 설치해 두고, 실행 단계에는 이 폴더만 복사한다 (pip 캐시·빌드 파일이 실행 이미지에 남지 않게)
RUN python -m venv /opt/venv
ENV PATH="/opt/venv/bin:$PATH"

COPY requirements.txt .
# 실행에 필요한 패키지만 설치한다 (pytest 등 테스트 도구는 requirements-dev.txt라 넣지 않는다)
RUN pip install --no-cache-dir -r requirements.txt

# ---------- 2단계: 실행 이미지 ----------
FROM python:3.12-slim

# 비루트 사용자. 호스트 데이터 폴더(/var/lib/monitoring/ai-analyzer) 소유자를 같은 번호로 맞춘다.
# 10002: 모니터링 VM에서 이미 쓰는 번호(prometheus 65534, grafana 472, loki 10001)와 겹치지 않게 골랐다
ARG APP_UID=10002
RUN groupadd --gid ${APP_UID} app \
    && useradd --uid ${APP_UID} --gid app --no-create-home --shell /usr/sbin/nologin app \
    && mkdir /data && chown app:app /data

COPY --from=build /opt/venv /opt/venv

WORKDIR /app
# 코드와 함께 프롬프트·런북·설정(라벨 매핑, 마스킹 규칙)을 넣는다. 소유자는 root라 앱이 고칠 수 없다
COPY app/ app/
COPY prompts/ prompts/
COPY runbooks/ runbooks/
COPY facts/ facts/
COPY config/ config/

ENV PATH="/opt/venv/bin:$PATH" \
    # 로그가 버퍼에 쌓이지 않고 바로 stdout으로 나가게 한다 (journald → Loki 수집이 늦지 않게)
    PYTHONUNBUFFERED=1 \
    # 읽기 전용 코드 폴더에 .pyc 파일을 만들려 하지 않게 한다
    PYTHONDONTWRITEBYTECODE=1 \
    # 중복 방지 DB 위치. Compose에서 호스트 데이터 폴더를 여기에 볼륨으로 붙인다
    DATA_DIR=/data

USER app
EXPOSE 8000

# slim 이미지에는 curl이 없어 파이썬으로 /healthz를 확인한다
HEALTHCHECK --interval=30s --timeout=5s --start-period=10s --retries=3 \
    CMD ["python", "-c", "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/healthz', timeout=3)"]

# --log-config: uvicorn이 앱보다 먼저 찍는 시작 로그도 JSON 한 줄 형식으로 남긴다
# --no-access-log: 헬스체크(30초마다) 접속 로그가 Loki에 쌓이지 않게 한다. 웹훅은 앱이 따로 로그를 남긴다
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000", \
     "--log-config", "config/uvicorn-logging.json", "--no-access-log"]
