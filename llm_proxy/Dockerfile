# LiteLLM 마스킹 프록시 이미지 (지시서 2-2)
# Holmes와 Bedrock 사이에서 모든 모델 요청을 마스킹한다. 에이전트와 별도 이미지, 별도 컨테이너다.
# 빌드는 레포 루트에서 한다 (에이전트의 마스킹 코드와 규칙 파일을 함께 넣어야 해서):
#   docker build -f llm_proxy/Dockerfile -t dangubi-aiops-litellm:local .
#
# 공식 LiteLLM 이미지 대신 python:3.12-slim에 pip로 설치한다.
# 공식 이미지는 쓰지 않는 DB 도구까지 들어 있어 크고 취약점 검사(Trivy)에 걸리기 쉽다.

# ---------- 1단계: 패키지 설치 ----------
FROM python:3.12-slim AS build

RUN python -m venv /opt/venv
ENV PATH="/opt/venv/bin:$PATH"

COPY llm_proxy/requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

# ---------- 2단계: 실행 이미지 ----------
FROM python:3.12-slim

# 비루트 사용자. 10003: 모니터링 VM에서 이미 쓰는 번호(prometheus 65534, grafana 472, loki 10001,
# ai-analyzer 10002)와 겹치지 않게 골랐다. 데이터 폴더가 없어 호스트 소유자를 맞출 필요는 없다
ARG APP_UID=10003
RUN groupadd --gid ${APP_UID} app \
    && useradd --uid ${APP_UID} --gid app --no-create-home --shell /usr/sbin/nologin app

COPY --from=build /opt/venv /opt/venv

WORKDIR /srv
# 마스킹 규칙과 코드는 에이전트와 같은 파일을 넣는다 (같은 커밋이라 두 경로의 규칙이 어긋나지 않는다)
COPY app/__init__.py app/masking.py app/
COPY config/masking.yaml config/
COPY llm_proxy/config.yaml llm_proxy/mask_request.py llm_proxy/masking_hook.py llm_proxy/

ENV PATH="/opt/venv/bin:$PATH" \
    PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    # app.masking과 hook 파일을 import할 수 있게 한다
    PYTHONPATH="/srv:/srv/llm_proxy" \
    MASKING_RULES_FILE=/srv/config/masking.yaml \
    # 시작할 때 GitHub에서 모델 가격표를 받지 않고 패키지에 든 것을 쓴다 (불필요한 바깥 연결을 만들지 않음)
    LITELLM_LOCAL_MODEL_COST_MAP=True \
    # 홈 폴더가 없는 사용자라 캐시 등을 쓸 곳을 /tmp로 둔다
    HOME=/tmp

USER app
EXPOSE 4000

# slim 이미지에는 curl이 없어 파이썬으로 확인한다. liveliness는 키 없이 부를 수 있는 생존 확인 주소다
HEALTHCHECK --interval=30s --timeout=5s --start-period=30s --retries=3 \
    CMD ["python", "-c", "import urllib.request; urllib.request.urlopen('http://127.0.0.1:4000/health/liveliness', timeout=3)"]

CMD ["litellm", "--config", "/srv/llm_proxy/config.yaml", "--host", "0.0.0.0", "--port", "4000"]
