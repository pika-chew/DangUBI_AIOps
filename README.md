# DangUBI_AIOps

UBI 프로젝트의 **AI 알람 분석 에이전트**. Alertmanager가 보낸 알람에 대해 주변 메트릭·로그·런북을 모아
Amazon Bedrock으로 원인 후보와 확인 명령어를 만들고, Slack AI 알람 채널에 올린다.

- 사람이 판단을 돕는 **보조 도구**다. 시스템을 바꾸는 기능은 없고, 제안하는 명령어도 읽기 전용만 남긴다.
- 상세 설계: [docs/implementation.md](docs/implementation.md)

## 동작 흐름

```
Alertmanager ──POST /webhook──▶ ai-analyzer (응답은 바로 200, 분석은 백그라운드)
                                   │
   0. 중복 확인 ── 30분 안에 분석한 알람이면 ──▶ 기존 Slack 메시지에 "🔁 반복 N회"만 고침 (끝)
   1. 컨텍스트 수집: Prometheus(알람 PromQL) · Loki(알람 라벨로 셀렉터) · runbooks/<alertname>.md
   2. 프롬프트 글 만들기 → 3. 마스킹(config/masking.yaml)
   4. Bedrock Converse 1회 호출 → 5. 답 검사(JSON 형식, 쓰기 명령어 제거)
   6. Slack chat.postMessage (분석에 실패해도 "AI 분석 실패(사유)"로 올린다)
```

**2단계 (`ANALYSIS_MODE=holmes`)** — 1~5 대신 Holmes에 조사를 맡긴다. 실패하면 위 1~5(기본 분석)로 전환한다.

```
   0. 중복 확인 (같음)
   1. 질문 글(알람 내용 + 런북) 만들기 → 마스킹
   2. Holmes POST /api/chat 1회 ── Holmes가 LiteLLM(마스킹) → Bedrock과 여러 번 주고받으며
                                    Prometheus·Loki를 직접 조회한다 (에이전트는 최종 답만 기다림)
   3. 답 검사 (1단계와 같음)
      └ 호출 실패 · 시간 초과(HOLMES_TIMEOUT_SECONDS) · 검사 실패 → 기본 분석(1단계 1~5)으로 전환
   4. Slack 전송. 하단에 "Holmes 조사 · 도구 N회" 또는 "Holmes 실패(사유) → 기본 분석"
```

기본값은 `ANALYSIS_MODE=basic`(1단계 방식만)이다. 운영에서는 infra env 파일이 `holmes`로 켠다.

`ai_analyze="true"` 라벨이 붙은 **firing** 알람만 분석한다. resolved는 무시한다.

## 폴더 구조

| 경로 | 내용 |
| --- | --- |
| `app/` | FastAPI 앱과 분석 파이프라인 (`main.py` → `pipeline.py`) |
| `app/context/` | Prometheus·Loki·런북 조회 |
| `prompts/` | 시스템 프롬프트(`system.md`), 인프라 환경 설명(`environment.md`), (2단계) Holmes 조사 지시문(`holmes_investigation.md`) |
| `runbooks/` | 알람별 런북. 없으면 `_default.md` |
| `config/` | Loki 라벨 매핑, 마스킹 규칙, uvicorn 로그 설정 |
| `llm_proxy/` | (2단계) LiteLLM 마스킹 프록시: hook, 프록시 설정, 이미지 |
| `holmes/` | (2단계) Holmes 설정 원본, 로컬 테스트용 compose와 조사 요청 스크립트 |
| `examples/` | 테스트용 가짜 알람 |
| `tests/` | pytest. 외부 서비스는 모두 모의 객체 |

배포 설정(Compose 서비스, env 파일, Alertmanager 경로, `ai_analyze` 라벨)은 infra 레포 `DangUBI_Infra`의
`ansible/roles/monitoring`에 있다.

## 로컬 실행 (Windows PowerShell 기준)

Python 3.12 이상이 필요하다.

```powershell
python -m venv .venv
.venv\Scripts\python.exe -m pip install -r requirements-dev.txt

# 환경 변수 파일. 값은 직접 채운다 (.env는 git에 올라가지 않는다)
Copy-Item .env.example .env
```

`.env`에서 채울 것:

- `SLACK_BOT_TOKEN`, `AWS_ACCESS_KEY_ID`, `AWS_SECRET_ACCESS_KEY`: 시크릿. 다른 곳에 붙여 넣지 않는다.
- `PROMETHEUS_URL`, `LOKI_URL`: 로컬에서는 모니터링 VM에 닿는 주소(SSH 터널 등)로 바꾼다. 닿지 않아도 앱은 돌고, 메시지에 "에이전트 조회 실패"로 표시된다.
- `DATA_DIR=./data`: 중복 방지 DB 위치. 비우면 기본값 `/data`가 되어 Windows에서는 `C:\data`에 생긴다.
- (2단계) `ANALYSIS_MODE=holmes`로 시험하려면 `HOLMES_URL=http://127.0.0.1:5050`과 `HOLMES_API_KEY`(Holmes 컨테이너와 같은 값)를 넣고 아래 "Holmes 로컬 테스트"로 Holmes를 먼저 띄운다. `holmes` 모드인데 `HOLMES_API_KEY`가 없으면 시작하지 않는다.

```powershell
.venv\Scripts\python.exe -m uvicorn app.main:app --port 8000 --log-config config/uvicorn-logging.json
```

시작 로그에 `"msg": "ai-analyzer started"`가 보이면 준비된 것이다. 필수 값이 빠졌으면 `설정 오류: ...`로 바로 멈춘다.

## 가짜 알람 보내기

[examples/alert-firing.json](examples/alert-firing.json)은 `os-cmp2`의 `NodeMemoryHigh` 알람이다.
메트릭·로그는 `startsAt` 앞뒤 `CONTEXT_MINUTES`분을 조회하므로, **`startsAt`을 몇 분 전 시각(UTC)으로 고친 뒤** 보낸다.

```powershell
curl.exe -s -X POST http://127.0.0.1:8000/webhook -H "Content-Type: application/json" --data-binary "@examples/alert-firing.json"
# {"status":"accepted","alerts":1}
```

- 몇 초 뒤 AI 알람 채널에 분석 메시지가 온다. 터미널 로그에서 `bedrock called`, `slack posted`를 볼 수 있다.
- **같은 요청을 다시 보내면** Bedrock을 부르지 않고, 앞 메시지 끝에 `🔁 반복 2회 · 마지막 HH:MM KST`가 붙는다.
  처음부터 다시 해 보려면 `data\ai-analyzer.db`를 지운다.
- 이 요청은 실제 Bedrock(유료)과 Slack을 호출한다.

## 테스트

```powershell
.venv\Scripts\python.exe -m pytest -q
```

Bedrock, Slack, Prometheus, Loki는 모의 객체로 대신하므로 인터넷이나 자격 증명 없이 돈다.

## Docker

```powershell
docker build -t dangubi-aiops:local .
docker run --rm -p 127.0.0.1:8000:8000 --env-file .env -e DATA_DIR=/data dangubi-aiops:local
```

- 비루트 사용자(UID/GID **10002**)로 실행한다. 운영에서는 호스트 `/var/lib/monitoring/ai-analyzer`를 `/data`에 붙이므로 그 폴더 소유자도 10002여야 한다.
- 이미지에 HEALTHCHECK(`/healthz`)가 들어 있다. 요청마다 남는 접속 로그는 끈다(헬스체크 로그가 Loki에 쌓이지 않게).

## LiteLLM 마스킹 프록시 (2단계)

Holmes가 부르는 모든 모델 요청을 `config/masking.yaml`로 마스킹한 뒤에만 Bedrock Haiku 4.5로 보내는 프록시다.
에이전트와 별도 이미지다. 에이전트의 마스킹 코드(`app/masking.py`)와 규칙을 함께 넣으므로 **레포 루트에서** 빌드한다.

```powershell
docker build -f llm_proxy/Dockerfile -t dangubi-aiops-litellm:local .

# AWS 키는 화면에 찍지 말고 환경 변수로만 넘긴다. 마스터 키는 로컬 확인용으로 아무 값이나 정한다
$env:LITELLM_MASTER_KEY = Read-Host "로컬 확인용 마스터 키"
docker run --rm -p 127.0.0.1:4000:4000 `
  -e AWS_ACCESS_KEY_ID -e AWS_SECRET_ACCESS_KEY -e LITELLM_MASTER_KEY `
  dangubi-aiops-litellm:local
```

```powershell
# 생존 확인 (키 없이)
curl.exe http://127.0.0.1:4000/health/liveliness

# 요청 1회. 컨테이너 로그에 {"event": "masking_done", ..., "masked": {...}}가 남는다
curl.exe http://127.0.0.1:4000/v1/chat/completions -H "Content-Type: application/json" `
  -H "Authorization: Bearer $env:LITELLM_MASTER_KEY" `
  -d '{\"model\":\"haiku\",\"max_tokens\":50,\"messages\":[{\"role\":\"user\",\"content\":\"hi from a@b.io\"}]}'
```

- 비루트 사용자(UID/GID **10003**)로 실행한다. 데이터 폴더는 없다.
- 채팅 요청만 받는다. 그 밖의 요청(임베딩 등)과 마스킹 중 오류가 난 요청은 Bedrock으로 보내지 않고 오류를 돌려준다.
- 로그에는 가린 개수만 남고 요청·응답 본문은 남지 않는다 (`turn_off_message_logging`).
- 스트리밍 요청(`"stream": true`)은 Bedrock `ConverseStream`으로 나간다. 이때 IAM에 `bedrock:InvokeModelWithResponseStream`이 필요하다 (지시서 2-1).

## Holmes 로컬 테스트 (2단계)

내 PC에서 LiteLLM + Holmes를 띄우고, SSH 터널로 **실제** Prometheus·Loki를 조회해 알람 1건을 조사시킨다.
데이터를 복사하지 않고 조회만 한다. Holmes에 켜진 도구는 Prometheus·Loki 조회뿐이다 ([holmes/config.yaml](holmes/config.yaml)).

**1. SSH 터널** (PowerShell 창 하나에 띄워 둔다. 창을 닫으면 끊긴다)

```powershell
ssh -N -L 9090:localhost:9090 -L 3100:localhost:3100 <사용자>@<모니터링 VM 주소>
```

모니터링 VM에 다른 서버를 거쳐 들어가야 하면, 거치는 서버까지만 SSH로 붙고 VM 주소로 전달한다.
거치는 서버에서 VM의 9090·3100에 닿아야 한다 (보안 그룹 허용 필요).

```powershell
ssh -N -L 9090:<모니터링 VM 주소>:9090 -L 3100:<모니터링 VM 주소>:3100 <사용자>@<거치는 서버>
```

`-N`이라 비밀번호 입력 후 아무것도 출력하지 않고 멈춘 것처럼 보이는 것이 정상이다.
`curl.exe -s http://localhost:9090/-/healthy`와 `curl.exe -s http://localhost:3100/ready`가 응답하면 된다.

**2. 실행** (다른 PowerShell 창. 키는 화면에 찍지 않고 환경 변수로만 넘긴다)

```powershell
$env:AWS_ACCESS_KEY_ID = Read-Host "AWS 액세스 키 ID"
$env:AWS_SECRET_ACCESS_KEY = Read-Host "AWS 시크릿 키"
$env:LITELLM_MASTER_KEY = Read-Host "로컬 확인용 LiteLLM 마스터 키 (아무 값)"
$env:HOLMES_API_KEY = Read-Host "로컬 확인용 Holmes API 키 (아무 값)"

docker compose -f holmes/docker-compose.local.yaml up -d --build
```

- AWS 키는 LiteLLM 컨테이너에만 들어간다. Holmes에는 AWS 키가 없다.
- 두 컨테이너 모두 `127.0.0.1`에만 열린다.
- 위 환경 변수가 없으면 compose 명령(`logs`, `down` 포함)이 멈춘다. 같은 창에서 실행하거나, 컨테이너 로그는 `docker logs dangubi-holmes-local-holmes-1`로 본다.

**3. 확인**

```powershell
# 켜진 도구: prometheus/metrics, grafana/loki가 enabled, core_investigation(조사 할 일 메모)만 있어야 한다
curl.exe -s -H "X-API-Key: $env:HOLMES_API_KEY" "http://127.0.0.1:5050/api/info?detail=full"

# 알람 1건 조사 (실제 Bedrock 유료 호출). 과거 알람으로 하려면 examples/alert-firing.json을 복사해
# 라벨과 startsAt을 실제 알람 값으로 바꾼다
.venv\Scripts\python.exe holmes/ask_local.py examples/alert-firing.json

# LiteLLM 로그: Bedrock 호출마다 masking_done이 1줄씩 (성공한 요청의 Bedrock 주소는 로그에 남지 않는다)
docker logs dangubi-holmes-local-litellm-1 2>&1 | Select-String "masking_done"

# Holmes 컨테이너에 AWS 키가 없는지 (AWS_EC2_METADATA_DISABLED만 나와야 한다)
docker exec dangubi-holmes-local-holmes-1 env | Select-String "^AWS_"

docker compose -f holmes/docker-compose.local.yaml down
```

`ask_local.py`는 에이전트와 같은 코드(`app/holmes_client.py`)로 보내고(지시문 + 환경 설명 + 알람 + 런북),
답을 1단계와 같은 검사(`parse_analysis`)로 확인한 뒤 호출된 도구, 소요 시간, 토큰을 출력한다. 에이전트 설정(`.env`)은 필요 없다.

## 평가 세트 실행 (2-8)

런북, 프롬프트, 코드, 모델을 바꾼 뒤 **과거에 실제로 울린 알람들**로 다시 조사시켜, 이전 결과와 점수를 비교한다.
사례 형식과 사례 추가 방법은 [evals/README.md](evals/README.md)에 있다.

위 "Holmes 로컬 테스트"의 1·2단계(터널, compose)를 띄운 상태에서 실행한다 (실제 Bedrock 유료 호출, 사례 1건에 약 $0.05~0.12).

```powershell
# 모든 사례를 1번씩. 결과 표는 evals/results/<날짜>-<label>.md 에 생긴다
.venv\Scripts\python.exe -m evals.run --label baseline

# 같은 사례도 답이 흔들리므로, 비교할 때는 3번씩 돌린다
.venv\Scripts\python.exe -m evals.run --label runbook-v1 --repeat 3

# 사례 하나만
.venv\Scripts\python.exe -m evals.run --label try --only pending-pg1

# 답지나 채점 규칙만 고쳤을 때: Holmes를 부르지 않고 저장된 답으로 다시 채점 (무료)
.venv\Scripts\python.exe -m evals.run --rescore evals/results/raw/2026-12-15-1005-baseline.json

# 운영과 같은 조건(사전 수집 켬) + 시각 고정 프록시 (비교 평가는 이 방식을 권장)
# 터널을 끄고, 모니터링 VM에 직접 닿는 주소(Tailscale 등)를 원본으로 준다
.venv\Scripts\python.exe -m evals.run --label try --repeat 3 --clamp --prometheus-url http://<모니터링 VM>:9090 --loki-url http://<모니터링 VM>:3100
```

- 자동 채점: 형식, 시각, 용량, 필수 언급, 금지 표현, 확신도, 명령어, 미래 조회. 원인 문장이 맞는지는 같은 이름의 `.judgments.yaml`에 1/0과 이유를 적고 `--rescore`로 표에 반영한다 ([evals/README.md](evals/README.md#원인-판정))
- `--clamp`: 평가는 과거 알람을 다시 조사하므로, Holmes가 "지금" 자료를 보면 당시에는 없던 회복 등을 근거로 점수가 좋아진다. 프록시가 Holmes가 보는 `localhost:9090`·`3100`에 서서 조회 끝·즉시 조회 시각을 분석 시각으로 자른다. 이때 미래 조회는 참고 항목이 되어 "전 항목 통과"에 넣지 않는다 ([evals/README.md](evals/README.md#시각-고정-프록시))
- 결과 표(md)는 커밋하고, Holmes 답 원문(`evals/results/raw/`)은 커밋하지 않는다
- 사례는 Prometheus 보존 기간(30일)이 지나면 다시 돌릴 수 없다. 사례 파일의 `source`에 날짜를 적어 둔다

## 에이전트 + Holmes 통합 테스트 (2단계)

위 "Holmes 로컬 테스트"의 1·2단계(터널, compose)를 띄운 상태에서, **에이전트를 거쳐** 알람 → Holmes 조사 → Slack 전송까지 운영과 같은 흐름으로 확인한다.
알람 신호만 Alertmanager 대신 직접 보내고, 조회(Prometheus·Loki), 분석(Bedrock), 전송(Slack)은 모두 실제로 일어난다.

**1. `.env`** (테스트 동안만. Slack은 AI 채널이 아닌 **테스트 채널**로)

```
SLACK_CHANNEL_ID=<테스트 채널 ID>
ANALYSIS_MODE=holmes
HOLMES_URL=http://127.0.0.1:5050
HOLMES_API_KEY=<compose 띄울 때 넣은 값과 같게>
PROMETHEUS_URL=http://localhost:9090
LOKI_URL=http://localhost:3100
```

- `HOLMES_API_KEY`는 어디서 발급받는 키가 아니라 **직접 정하는 비밀번호**다. Holmes 컨테이너와 `.env`에 같은 값만 넣으면 된다.
  다르면 Holmes가 401을 돌려주고 매번 기본 분석으로 넘어간다. compose를 띄운 창에서 `.env` 값을 그대로 쓰려면:

  ```powershell
  $env:HOLMES_API_KEY = ((Select-String -Path .env -Pattern '^HOLMES_API_KEY=(.*)').Matches[0].Groups[1].Value).Trim()
  docker compose -f holmes/docker-compose.local.yaml up -d
  ```

- 기본 분석(Nova)은 `.env`의 AWS 키를 쓴다. 대체 경로가 동작하려면 이 키로 Nova 2 Lite를 호출할 수 있어야 한다.

**2. 에이전트 실행** (새 PowerShell 창)

```powershell
# 모드마다 중복 방지 DB를 따로 쓴다. 같은 폴더면 두 번째로 보낸 같은 알람이 "반복"으로 처리돼 분석하지 않는다
$env:DATA_DIR = ".\data-holmes"
.venv\Scripts\python.exe -m uvicorn app.main:app --port 8000 --log-config config/uvicorn-logging.json
```

시작 로그의 `"analysis_mode": "holmes"`를 확인한다.
1단계 방식과 나란히 비교하려면 다른 창에서 `$env:ANALYSIS_MODE = "basic"`, `$env:DATA_DIR = ".\data-basic"`으로 `--port 8001`에 하나 더 띄운다 (환경 변수가 `.env`보다 우선한다).

**3. 알람 보내기**

과거에 실제로 울린 알람을 같은 라벨로 보내면 정답을 알고 비교할 수 있다. Holmes는 알람의 `startsAt` 기준으로 조회하므로 지난 알람도 된다(보존 기간 안).

```powershell
curl.exe -s -X POST http://127.0.0.1:8000/webhook -H "Content-Type: application/json" --data-binary "@<알람 JSON>"
```

- 알람마다 `groupKey`를 다르게 둔다. 같은 `groupKey`는 반복으로 처리된다.
- 1건에 20~40초, 약 $0.04~0.12(Haiku 4.5)가 든다. 기본 분석은 2~4초, 0.1센트 미만이다.

에이전트 로그에서 볼 것:

| 로그 | 의미 |
|---|---|
| `holmes called` | 조사 시간, 호출한 도구 이름·횟수(실패 수), 토큰. `error`가 있으면 Holmes 실패 |
| `analysis parsed` (`method: holmes`) | Holmes 답이 형식 검사를 통과함. 확신도, 걸러낸 명령어 수 |
| `analysis unparsed` | 답이 형식 검사에서 떨어짐. 실패 이유(`detail`)와 답의 앞뒤 200자 |
| `analysis fallback` | Holmes 실패 → 기본 분석으로 전환. `reason`이 Slack 꼬리말에도 나온다 |
| `slack posted` | 전송 결과 |

**4. 대체 경로 확인** (Holmes가 죽어도 알람이 빠지지 않는지)

```powershell
docker stop dangubi-holmes-local-holmes-1     # → reason "연결 실패: ConnectError" (2초 안)
docker start dangubi-holmes-local-holmes-1

docker stop dangubi-holmes-local-litellm-1    # → reason "HTTP 500: litellm.InternalServerError ..." (Holmes가 다시 시도해 15~20초)
docker start dangubi-holmes-local-litellm-1
```

멈춘 상태에서 아직 보내지 않은 `groupKey`의 알람을 하나씩 보내면, 두 경우 모두 꼬리말이 "Holmes 실패(...) → 기본 분석"인 메시지가 와야 한다.

끝나면 에이전트 창을 `Ctrl+C`로 멈추고, compose를 띄운 창에서 `docker compose -f holmes/docker-compose.local.yaml down`, `.env`의 채널과 모드를 되돌린다.

## CI/CD (Jenkins)

[Jenkinsfile](Jenkinsfile) — Multibranch Pipeline. 작업 브랜치 → `main` PR로 머지한다.

| 단계 | PR | main |
| --- | --- | --- |
| Secret Scan (Gitleaks, 오탐 예외는 `.gitleaksignore`) | ✅ | ✅ |
| Test (pytest) | ✅ | ✅ |
| SCA (Trivy, `requirements.txt`·`llm_proxy/requirements.txt`의 HIGH/CRITICAL) | ✅ | ✅ |
| Plan Images (infra에 기록된 이미지 커밋과 비교해 바뀐 이미지만 고름) | | ✅ |
| Image Build & Scan (Trivy, 이미지의 CRITICAL) | | ✅ |
| Push to GHCR (`dangubi-aiops`, `dangubi-aiops-litellm`, 태그 = git sha 7자리) | | ✅ |
| Sync Infra (infra 레포의 이미지 값을 새 태그·digest로 갱신. 빌드하지 않은 이미지는 그대로) | | ✅ |

이미지는 2개다: 에이전트(`Dockerfile`)와 LiteLLM 마스킹 프록시(`llm_proxy/Dockerfile`). main 빌드는 **바뀐 쪽만** 빌드한다.
공용 마스킹 파일(`app/masking.py`, `config/masking.yaml`)이 바뀌면 둘 다, 문서·테스트만 바뀌면 둘 다 건너뛴다.

모니터링 VM에 실제로 반영되는 것은 infra 레포에서 `ansible-playbook playbooks/monitoring.yml`을 실행할 때다.

## 로그

모든 로그는 JSON 한 줄로 stdout에 남는다 → journald → Alloy → Loki. Grafana에서 `{container="ai-analyzer"} | json`으로 본다.
시크릿과 마스킹 전 로그 원문은 로그에 남기지 않는다.

2단계 로그: `holmes called`(소요 시간, 도구 수·이름, 토큰, 실패 사유), `analysis fallback`(기본 분석 전환 사유),
`analysis parsed`의 `method`(holmes/basic). Holmes에 보낸 질문 원문과 도구 결과는 남기지 않는다.
