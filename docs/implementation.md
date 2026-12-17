# AI 알람 분석 에이전트 구현 지시서

이 문서는 Claude Code가 "AI 알람 채널" 에이전트를 단계별로 구현하기 위한 지시서다.
설계 배경과 의도는 별도의 「AI 알람 채널 설계서」에 있고, 이 문서는 **무엇을, 어디에, 어디까지, 어떻게 확인하는지**를 정한다.

---

## 1. 목표 요약

- 기존 알람 채널은 그대로 두고, **미리 선별한 알람만 AI 분석과 함께 받는 Slack 채널(AI 알람 채널)** 을 만든다.
- 에이전트는 모니터링 VM(observability-vm)의 기존 Docker Compose 스택에 서비스 하나로 추가되는 Python 프로그램이다.
- 에이전트가 알람을 받아 메트릭·로그를 모으고, AWS Bedrock을 호출해 원인 후보를 받은 뒤 AI 알람 채널에 올린다.
- 판단은 Bedrock이 하고, 데이터 조회·도구 실행·전송은 모두 에이전트가 한다.
- **2단계부터는 조사를 HolmesGPT(오픈소스 조사 에이전트)가 맡는다.** 에이전트는 알람 접수, 중복 방지, 결과 검사, Slack 전송과 비상용 분석(1단계 방식)을 계속 맡는다. Holmes가 부르는 모든 모델 호출은 LiteLLM 프록시에서 마스킹한 뒤 Bedrock으로 나간다. 그래서 모니터링 VM의 AI 관련 서비스는 3개(`ai-analyzer`, `holmes`, `litellm`)가 된다 (5장 2단계).
- **모든 통신은 에이전트가 먼저 여는 아웃바운드(HTTPS)다.** AWS에서 모니터링 VM으로 들어오는 연결을 만들지 않는다.

---

## 2. 환경 정보

### 2.1 확인된 정보 (infra 레포 기준)

| 항목 | 값 | 위치 |
| --- | --- | --- |
| infra 레포 | `pika-chew/DangUBI_Infra` | |
| 모니터링 VM | observability-vm, Floating IP 10.20.0.140, 사설 IP 172.16.20.20 | `ansible/inventory/hosts.yml` |
| 배포 방식 | Ansible `monitoring` 롤이 템플릿을 렌더링하고 `docker_compose_v2`로 기동 | `ansible/playbooks/monitoring.yml` |
| Compose 템플릿 | `ansible/roles/monitoring/templates/docker-compose.yml.j2` | VM에는 `/opt/monitoring/docker-compose.yml`로 렌더링 |
| 이미지·포트 변수 | `ansible/roles/monitoring/defaults/main.yml` | |
| 설정 폴더 / 데이터 폴더 | `/opt/monitoring` / `/var/lib/monitoring` | defaults |
| Alertmanager 설정 | `ansible/roles/monitoring/templates/alertmanager.yml.j2` | 기존 Slack은 Incoming Webhook(`slack_api_url`) |
| 알람 규칙 | `ansible/roles/monitoring/files/rules/*.yml` (29개) | Jinja 렌더링 없이 복사됨 |
| Prometheus 수집 설정 | `ansible/roles/monitoring/templates/prometheus.yml.j2` | Compose 서비스는 서비스 이름으로 직접 수집 |
| 컨테이너 로그 | Compose `logging: journald` → Alloy가 수집 | 수집 대상 컨테이너 목록: `ansible/inventory/group_vars/monitoring/vars.yml`의 `alloy_journal_containers` |
| Loki 라벨 (모니터링 VM 컨테이너) | `container`, `unit`, 공통 라벨 `env`, `cluster` | `ansible/roles/alloy/templates/config.alloy.j2` |
| 시크릿 | ansible-vault 암호화 파일, `vault_` 접두어 | `ansible/inventory/group_vars/monitoring/vault.yml` |
| Grafana 외부 주소 | 변수 `grafana_external_url` | defaults (에이전트는 2026-12-12부터 쓰지 않음, 4.3) |
| Docker 네트워크 MTU | 1450 (`monitoring_docker_mtu`) | Compose 기본 네트워크에 이미 적용 |
| Jenkins | jenkins-vm, Ansible을 로컬에서 실행 가능 | `hosts.yml` (`ansible_connection: local`) |
| AWS 알람 SNS 토픽 | `${name_prefix}-alarms` (`ubi-dev-alarms`) | `terraform_aws/modules/monitoring/notifications.tf` |
| CloudWatch Alarm | `aws_cloudwatch_metric_alarm.pipeline` (13개, 이름 `ubi-dev-<키>`) | `terraform_aws/modules/monitoring/alarms.tf` |
| Terraform 적용 방식 | Jenkins Multibranch: PR → Plan → Approve → Apply | `terraform_aws/Jenkinsfile` |
| AWS 리전 | ap-northeast-2 | |

### 2.2 컨테이너 안에서 쓰는 주소

에이전트는 같은 Compose 네트워크에 들어가므로 `localhost`가 아니라 **서비스 이름**으로 접근한다.

| 대상 | 주소 |
| --- | --- |
| Prometheus | `http://prometheus:9090` |
| Loki | `http://loki:3100` |
| Alertmanager | `http://alertmanager:9093` |
| 에이전트 (Alertmanager가 웹훅을 보낼 주소) | `http://ai-analyzer:8000/webhook` |
| (2단계) LiteLLM 프록시 | `http://litellm:4000` |
| (2단계) Holmes 서버 | `http://holmes:5050` |

에이전트 포트는 **호스트에 열지 않는다**(같은 네트워크의 Alertmanager만 접근). Holmes와 LiteLLM 포트도 같은 규칙을 따른다. 로컬 디버깅이 필요하면 `127.0.0.1`에만 바인딩한다.

### 2.3 사람이 채울 정보

| 항목 | 값 |
| --- | --- |
| 에이전트 코드 Git 레포 | `pika-chew/DangUBI_AIOps` |
| 이미지 레지스트리 경로 (GHCR) | `ghcr.io/pika-chew/dangubi-aiops` |
| Bedrock 모델 ID (1단계, 2단계 비상용) | Amazon Nova 2 Lite (`global.amazon.nova-2-lite-v1:0`) |
| Bedrock 모델 ID (2단계 조사) | Claude Haiku 4.5 (`global.anthropic.claude-haiku-4-5-20251001-v1:0`). Claude Haiku 5.5는 계정에서 사용 불가 |
| Slack AI 알람 채널 ID | `C0CQ39GJNJD` (앱 이름: `DangUBI AIOps`). 코드에는 넣지 않고 환경 변수 `SLACK_CHANNEL_ID`로 받는다 |
| K8s 로그의 Loki 라벨 이름 | `namespace`, `pod`, `container`, `app`, `node` + 공통 `env="private"`, `cluster="k8s"` (`DangUBI_GitOps/helm/alloy/values.yaml`의 `discovery.relabel "pod_logs"`) |
| Python 버전 | 3.12 |

---

## 3. 기술 스택과 레포 구조

- Python 3.12, FastAPI(웹훅 수신), httpx(HTTP 조회), boto3(Bedrock Converse API, SQS, CloudWatch), Slack Web API(`chat.postMessage`, `chat.update`)
- (2단계) HolmesGPT: 알람을 받아 메트릭·로그 조회 도구를 스스로 골라 쓰며 원인을 찾는 오픈소스 조사 에이전트(CNCF Sandbox, Apache-2.0). HTTP 서버 모드로 띄워 에이전트가 호출한다
- (2단계) LiteLLM 프록시: 여러 모델 API를 한 주소로 묶어 주는 프록시. 여기서는 Holmes와 Bedrock 사이에서 요청을 마스킹하는 검문소로 쓴다
- AI 채널은 Bot Token으로 보낸다. 반복 횟수 갱신(`chat.update`)이 필요하기 때문이다. 기존 채널의 Incoming Webhook은 건드리지 않는다.
- 설정은 환경 변수로 받는다. 값은 코드에 하드코딩하지 않는다.
- 프롬프트와 런북은 코드가 아니라 **마크다운 파일**로 관리해, 코드를 고치지 않고 수정할 수 있게 한다.

에이전트 레포 권장 구조 (Claude Code가 더 나은 구조를 제안해도 된다):

```
DangUBI_AIOps/
├── CLAUDE.md
├── docs/implementation.md   # 이 문서
├── app/
│   ├── main.py              # FastAPI, /webhook, /healthz, (5단계) /metrics
│   ├── config.py            # 환경 변수 로딩
│   ├── pipeline.py          # 분석 흐름. (2단계) ANALYSIS_MODE에 따라 Holmes 또는 1단계 방식, 실패 시 1단계 방식
│   ├── holmes_client.py     # (2단계) Holmes HTTP API 호출, 시간 한도
│   ├── context/             # Prometheus, Loki 조회 (1단계 방식·비상용 분석에서 사용)
│   ├── prompt.py            # 1단계 방식 프롬프트 조립
│   ├── bedrock.py           # Converse 1회 호출 (1단계 방식·비상용 분석)
│   ├── analysis.py          # 모델 답 형식 검사, 쓰기 명령 차단
│   ├── masking.py           # Bedrock 전송 전 민감정보 마스킹 (1단계 방식)
│   ├── dedup.py             # 중복 방지
│   ├── slack.py             # AI 채널 메시지 작성·전송
│   ├── sqs_worker.py        # (3단계) AWS 알람 수신
│   └── anomaly.py           # (4단계) 보조 경로 감지
├── llm_proxy/               # (2단계) LiteLLM 프록시 설정, 마스킹 hook (config/masking.yaml 공유). litellm 패키지와 이름이 겹치지 않게 llm_proxy로 둔다
├── holmes/                  # (2단계) Holmes 설정 (켜는 도구, 단계 한도, 모델 주소), 조사 지시문
├── prompts/system.md
├── runbooks/                # <alertname>.md, _default.md
├── config/                  # 마스킹 패턴, Loki 라벨 매핑, (3단계) AWS 알람 허용 목록 등
├── infra-drafts/            # infra 레포에 반영할 변경 초안 (적용 전 검토용)
├── tests/
├── Dockerfile
├── Jenkinsfile              # (1단계) CI: 테스트·검사·이미지 push, (5단계) CD 연동
├── .env.example
└── README.md
```

---

## 4. 공통 요구사항

### 4.1 설정값 (모두 임시값, 환경 변수로 조정 가능하게)

| 환경 변수 | 임시값 | 의미 |
| --- | --- | --- |
| `CONTEXT_MINUTES` | 10 | 알람 전후 몇 분의 메트릭·로그를 모을지 |
| `LOG_MAX_LINES` | 100 | 1차 컨텍스트에 넣을 로그 최대 줄 수 |
| `CONTEXT_MAX_ALERTS` | 3 | 알람 묶음 1개에서 컨텍스트를 모을 알람 수 (나머지는 "외 N건") |
| `DEDUP_WINDOW_MINUTES` | 30 | 같은 알람을 다시 분석하지 않을 시간 |
| `BEDROCK_MAX_TOKENS` | 1500 | 응답 최대 토큰 |
| `BEDROCK_TEMPERATURE` | 0.1 | 낮을수록 일관된 답변. 값이 비어 있으면 요청에 넣지 않는다 (Claude Haiku 5.5는 기본값이 아닌 temperature를 거부하므로, 모델 교체 시 비워 둔다) |
| `ANALYSIS_MODE` | `basic` | (2단계) `holmes`: Holmes 조사, 실패 시 1단계 방식 / `basic`: 1단계 방식만 (비교·긴급 전환용). 코드 기본값은 `basic`이고 운영은 2-6에서 infra env 파일로 `holmes`를 켠다 (Holmes 배포 전에 이미지가 올라가도 동작이 바뀌지 않게, 2026-12-12 결정) |
| `HOLMES_URL` | `http://holmes:5050` | (2단계) Holmes 서버 주소 |
| `HOLMES_TIMEOUT_SECONDS` | 180 | (2단계) Holmes 조사 1회 최대 시간. 넘으면 1단계 방식으로 전환 |
| `HOLMES_API_KEY` | (시크릿) | (2단계) Holmes 서버의 API 키와 같은 값. `ANALYSIS_MODE=holmes`일 때만 필수 (없으면 시작 실패) |

Holmes 쪽 한도는 `holmes/` 설정 파일에 둔다 (환경 변수가 아님).

| 설정 | 임시값 | 의미 |
| --- | --- | --- |
| `max_steps` | 10 | (2단계) Holmes 조사 1회의 최대 단계(모델 호출) 수 |
| Prometheus 쿼리 시간 한도 | 기본 20초, 최대 60초 | (2단계) `query_timeout_seconds_default`/`_hard_max` (2-3에서 확인) |
| Loki 조회 | 시간 한도 20초, 기본 최근 7일·최대 100줄 | (2단계) `timeout_seconds`. 기간·줄 수 기본값은 Holmes 코드 값이고 모델이 바꿀 수 있다 (2-3에서 확인) |

### 4.2 마스킹

- 모델 호출이 해외 리전에서 처리될 수 있으므로, **Bedrock에 보내기 전에 로그·라벨의 민감정보를 마스킹**한다.
- 1차 대상: 이메일, 전화번호, 차량 식별자(VIN 등), 위도·경도 좌표, 토큰·키 형태의 문자열.
- 패턴은 `config/` 아래 설정 파일로 관리해 추가할 수 있게 한다. 마스킹 동작은 단위 테스트로 확인한다.
- (2단계) Holmes 경로는 Holmes가 Bedrock을 직접 부르지 않고 **LiteLLM 프록시를 거친다.** 프록시의 마스킹 hook이 같은 `config/masking.yaml`로 모든 요청(도구 결과 포함)을 마스킹하고, 마스킹 중 오류가 나면 요청을 보내지 않고 막는다.
- (2단계) Holmes 컨테이너에는 AWS 키를 주지 않는다. AWS 키는 LiteLLM에만 둔다. 그래서 Holmes가 프록시를 건너뛰고 Bedrock을 부를 수 없다 (`AWS_EC2_METADATA_DISABLED=true`도 함께 설정).

### 4.3 AI 채널 메시지 형식

설계서 4번의 예시 형식에서 시작해, 2026-12-12에 가독성 기준으로 바꿨다.
AIOps 도구들(New Relic, Datadog, Rootly)의 Slack 메시지처럼 **결론(원인 후보)을 먼저**, 섹션은 **인용(>)의 세로 막대로 묶고**, 부가 정보(모델·토큰)는 **하단에 작게** 둔다.

```
⚠️ *[AI 분석] <알람 이름> · <대상>*
발생 : <KST 시각> / 심각도 : <severity> / 선별 : <기본 경로 | 보조 경로 (사유)>

> *원인 후보* · 확신도 <높음 | 보통 | 낮음>
> <가장 유력한 원인>

> *근거*
> • <근거 1~3개>

> *확인 명령어*
> • <설명>
>   `<읽기 전용 명령어 또는 쿼리>`

> *부족한 자료*            (있을 때만)
> • <항목>

_<분석 방식> · <모델> · 입력 N / 출력 N 토큰_
```

- 심각도 표시: critical 🚨, warning ⚠️, info 📢, 그 밖 ⚪.
- 대상: K8s 알람은 `namespace/객체 이름`(pod, deployment 등), 그 밖은 `node` → `instance` → `job` 순으로 처음 있는 값. K8s 알람의 `instance`는 수집기 주소(kube-state-metrics)라 쓰지 않는다 (2-5에서 수정).
- 비어 있는 섹션(근거, 확인 명령어, 부족한 자료)은 넣지 않는다.
- 명령어는 설명 다음 줄에 둔다. 명령어가 길어도 설명과 섞이지 않게 하기 위해서다.
- Grafana 링크는 넣지 않는다 (2026-12-12 결정). 그래서 `GRAFANA_EXTERNAL_URL` 설정도 없앴다 (infra env 파일의 값은 2-6에서 정리).
- 분석에 실패하면 메시지를 버리지 않고, 알람 요약과 함께 "AI 분석 실패(사유)"를 올린다.
- 하단: basic 모드는 `<모델> · 입력 … / 출력 … 토큰`. (2단계) Holmes 조사는 `Holmes 조사 · 도구 N회 · 입력 … / 출력 … 토큰`, Holmes 실패로 전환되면 `Holmes 실패(사유) → 기본 분석 · <모델> · …`.
- 30분 안에 같은 알람이 다시 오면 새 메시지 대신 처음 메시지 끝에 `🔁 반복 N회 · 마지막 HH:MM KST`를 붙인다.

### 4.4 시스템 프롬프트 (`prompts/system.md`) 초안 요구사항

- 역할: 하이브리드(OpenStack 온프렘 + AWS) 관측 환경의 알람을 분석하는 운영 보조자
- 답변은 한국어, 명령어·쿼리는 원문 그대로
- 위 4.3 형식을 정확히 지킨다
- 읽기 전용 명령어만 제안한다 (상태를 바꾸는 명령어 금지 목록 포함)
- 주어진 자료에 없는 사실을 지어내지 않는다. 근거가 부족할 때의 표시 방법은 초안을 제안하고 나와 함께 정한다
- 프롬프트 문구는 Claude Code가 초안을 쓰고, 내가 검토 후 확정한다

### 4.5 로그

- 에이전트 로그는 JSON 한 줄 형식으로 stdout에 남긴다. Compose의 journald 로깅을 통해 Alloy → Loki로 수집된다 (`alloy_journal_containers`에 `ai-analyzer` 추가 필요).
- 로그에 시크릿, 마스킹 전 원문 로그를 남기지 않는다.
- (2단계) LiteLLM은 요청·응답 본문을 로그나 DB에 남기지 않게 설정한다 (verbose 로그 끔, 요청 저장 끔). 마스킹 전 원문이 프록시를 지나가기 때문이다. `holmes`, `litellm`도 `alloy_journal_containers`에 추가한다.

### 4.6 infra 레포 변경 방식

- infra 레포 변경은 먼저 에이전트 레포의 `infra-drafts/`에 **초안**으로 만든다.
- 내가 검토·승인하면 infra 레포에 브랜치를 만들어 반영하고 PR로 올린다.
- 변경 대상 파일과 이유를 표로 정리해 함께 보여준다.

### 4.7 브랜치와 PR

- 기존 레포 규칙을 따른다: `feature/<기능>`, `fix/<내용>`. 브랜치 이름에 단계 번호는 넣지 않는다
- 흐름: 작업 브랜치 → `main` (PR, CI 통과 후 머지). `develop` 브랜치는 두지 않는다
  - 왜: 이미지는 `main` 머지 때만 push하고 배포 환경도 하나뿐이라, `develop`을 거쳐도 추가로 확인되는 것이 없다 (`DangUBI_Collector`와 같은 방식)
- 단계 번호는 PR 제목에 넣는다. 예: `[1단계] 기본 분석 파이프라인`


---

## 5. 단계별 작업

### 0단계: 사전 준비 (사람이 직접 한다)

Claude Code는 이 단계의 **체크리스트와 필요한 IAM 정책 JSON, Slack 앱 권한 목록만 작성**해준다. 실행은 내가 한다.

- [x] Bedrock 콘솔(서울 리전)에서 사용할 모델 접근 확인. Claude 계열이면 AWS Marketplace 구독이 되는지 확인
- [x] 에이전트 전용 IAM 사용자 생성 (Terraform이 아니라 콘솔에서. 액세스 키가 Terraform state에 남지 않게 하기 위함). 권한은 `bedrock:InvokeModel`(사용할 모델과 inference profile ARN만). 3단계에서 SQS·CloudWatch 읽기 권한 추가
- [x] Slack 앱 생성, Bot Token 발급 (권한: `chat:write` 등 최소한), AI 알람 채널 생성 후 봇 초대
- [x] 모니터링 VM에서 Bedrock, Slack으로 HTTPS 아웃바운드가 되는지 확인

**완료 조건:** 모니터링 VM에서 AWS CLI로 선택한 모델에 Converse 호출 1회 성공, Slack 테스트 메시지 1회 전송 성공

**결과:** 2026-12-07 완료. 상세 절차와 결과는 `docs/stage0-setup.md`

---

### 1단계: 기본 분석 파이프라인

**목표:** 기본 경로 알람 1건이 들어오면, 컨텍스트를 모아 Bedrock을 1회 호출하고 AI 채널에 메시지를 올린다.

**에이전트 레포에 만들 것**
1. FastAPI 앱: `POST /webhook`(Alertmanager 웹훅 형식), `GET /healthz`
   - 웹훅은 즉시 200을 반환하고, 분석은 백그라운드에서 처리한다
   - `status=resolved` 알람은 분석하지 않는다
2. 1차 컨텍스트 수집
   - 메트릭: 알람의 `generatorURL`에 들어 있는 PromQL 식을 추출해, 알람 전후 `CONTEXT_MINUTES` 범위로 Prometheus `query_range` 조회
   - 로그: 알람 라벨로 Loki 셀렉터를 만들어 같은 범위 조회 (라벨 이름 매핑은 설정으로 분리. 모니터링 VM 컨테이너는 `container`, K8s는 2.3에서 확인한 라벨), 최대 `LOG_MAX_LINES`
   - 런북: `runbooks/<alertname>.md`, 없으면 `_default.md`
   - 각 조회는 실패해도 전체 분석을 멈추지 않는다 (빈 값으로 진행하고 로그만 남김)
3. 마스킹 (4.2) 후 Bedrock Converse API 1회 호출 (도구 없이)
4. 중복 방지: `groupKey + alertname` 기준으로 `DEDUP_WINDOW_MINUTES` 안의 반복은 새로 분석하지 않고, 기존 Slack 메시지에 반복 횟수만 갱신한다. 상태는 재시작해도 유지되도록 SQLite 파일에 저장한다 (데이터 폴더 `/var/lib/monitoring/ai-analyzer`를 볼륨으로)
5. Slack 전송 (4.3 형식)
6. `Dockerfile` (비루트 사용자로 실행, 데이터 폴더 소유자와 UID 맞추기)
7. `README.md`: 로컬 실행 방법, 테스트용 가짜 알람 `curl` 예시
8. `Jenkinsfile` (CI + infra 이미지 값 갱신. 자동 배포·롤백은 5단계)
   - `DangUBI_Collector`의 Jenkinsfile 패턴을 따른다 (Multibranch, 도구는 공식 컨테이너 이미지로 실행, MTU 1450 CI 네트워크, Slack 결과 알림)
   - PR 빌드: Gitleaks → pytest → SCA (Trivy로 `requirements.txt` 검사)
   - `main` 머지 빌드: 위 단계 + 이미지 빌드·Trivy 스캔 → GHCR push (`ghcr.io/pika-chew/dangubi-aiops`, 태그 = git sha 7자리) → infra 레포 `ansible/inventory/group_vars/monitoring/ai_analyzer_image.yml`을 새 태그·digest로 갱신
   - GHCR push 인증은 기존 Jenkins Credentials(`ghcr-push`)를 재사용한다

**사람이 할 일 (Claude Code는 절차만 안내)**
- Jenkins에 Multibranch Pipeline Job 생성 (Collector Job과 같은 Branch Sources 설정)
- GHCR 패키지가 비공개이므로, 모니터링 VM이 이미지를 받을 **읽기 전용 토큰**(`read:packages`)을 발급해 vault에 넣는다

**infra 레포 변경 초안 (`infra-drafts/`)**
1. `roles/monitoring/defaults/main.yml`: `ai_analyzer_image`, 관련 설정 변수 추가
2. `roles/monitoring/templates/docker-compose.yml.j2`: `ai-analyzer` 서비스 추가
   - `logging: *journald`, `restart: unless-stopped`, `mem_limit` 지정, 호스트 포트 열지 않음
   - `env_file`로 시크릿 파일을 읽음 (아래 3번)
   - 기존 서비스는 수정하지 않음
3. `roles/monitoring/templates/ai-analyzer.env.j2` + `tasks/main.yml`: Grafana의 `grafana.env.j2`와 같은 방식으로 env 파일을 0600, `no_log: true`로 렌더링
4. `inventory/group_vars/monitoring/vars.yml`: `vault_` 변수 참조 추가 (`ai_analyzer_aws_access_key_id` 등), `alloy_journal_containers`에 `ai-analyzer` 추가
5. `inventory/group_vars/monitoring/vault.yml`에 추가할 **키 이름 목록만** 안내 (값은 내가 `ansible-vault edit`로 직접 넣는다)
6. `roles/monitoring/tasks/main.yml`: 데이터 폴더 생성 항목에 `ai-analyzer` 추가
7. `templates/alertmanager.yml.j2`: `ai_analyze = "true"` 매처로 에이전트 웹훅(`http://ai-analyzer:8000/webhook`)에 보내는 route를 **맨 앞**에 추가하고 `continue: true`로 기존 경로가 계속 처리되게 한다. Watchdog과 `type="event"` 경로 동작은 바뀌지 않아야 한다
8. `files/rules/` 중 하나에 `ai_analyze: "true"` 라벨 예시 1개
9. `roles/monitoring/tasks/main.yml`: 비공개 GHCR 이미지를 받기 위한 로그인 task (`community.docker.docker_login`, `no_log: true`, 토큰은 `vault_` 변수)

**하지 않을 것:** 도구 루프, AWS 알람, 보조 경로, CD(infra 태그 자동 갱신, 자동 배포, 롤백)

**완료 조건**
- `pytest`가 로컬에서 통과한다 (외부 서비스 모의)
- PR을 올리면 Jenkins CI(Gitleaks, pytest, 빌드, Trivy)가 통과한다
- `main`에 머지하면 GHCR에 `dangubi-aiops:<git sha>` 이미지가 올라간다
- infra 레포 변경을 반영하고 `ansible-playbook playbooks/monitoring.yml --ask-vault-pass`로 배포하면 에이전트 컨테이너가 뜬다
- 모니터링 VM 안에서 가짜 알람을 에이전트에 보내면(예: `docker compose exec`나 Alertmanager API로 테스트 알람 발생) AI 채널에 4.3 형식 메시지가 온다
- 같은 가짜 알람을 다시 보내면 새 메시지 대신 반복 횟수가 갱신된다
- Grafana(Loki)에서 `{container="ai-analyzer"}`로 에이전트 로그가 보인다
- 에이전트 컨테이너를 꺼도 기존 알람 채널은 정상적으로 알람을 받는다

---

### 2단계: Holmes 조사 (HolmesGPT + LiteLLM 마스킹 프록시)

**목표:** 알람이 들어오면 조사 담당 AI(HolmesGPT)가 메트릭·로그를 스스로 골라 조회하며 원인을 좁히고, 에이전트가 그 결과를 검사해 AI 채널에 올린다. Holmes가 실패하면 1단계 방식(비상용 분석)으로 메시지를 반드시 보낸다.

**결정 배경**
- 도구 루프를 직접 만드는 대신 HolmesGPT를 쓴다. 조사 루프, 도구 연결, 단계 한도를 직접 만들고 유지할 필요가 없기 때문이다.
- 2026-12-11 로컬 PoC 결과 (가짜 도구, 시나리오 2개, 9회 실행):
  - 9회 모두 완료했고, 쓰기 명령 제안은 0건이었다.
  - 프록시를 거친 모델 요청에서 가짜 민감정보가 Bedrock으로 나간 경우는 0건이었다. 프록시를 건너뛴 직접 호출은 AWS 키가 없어 실패했다.
  - 알람당 비용은 약 $0.03(입력 약 28k 토큰), CLI 기준 실행 시간은 50~80초였다.
- 조사 모델은 Claude Haiku 4.5로 한다. 같은 PoC에서 Nova 2 Lite는 쓰기 명령을 제안한 경우가 있어(6회 중 2회) 조사용으로 쓰지 않는다. Nova 2 Lite는 비상용 분석에 그대로 쓴다.

**구성**

```
Alertmanager → ai-analyzer ─(ANALYSIS_MODE=holmes)→ holmes ─ 조회(읽기) → prometheus, loki
                    │                                  └─ 모델 호출 → litellm(마스킹) → Bedrock Haiku 4.5
                    │  Holmes 실패·시간 초과
                    └→ 1단계 방식 (context → masking → Bedrock Nova 2 Lite 1회)
                    ↓
               analysis.py 검사 → Slack
```

- **비상용 분석(1단계 방식)의 역할:** Holmes, LiteLLM, Haiku 중 하나가 실패해도 분석 메시지가 나가게 한다. 이 경로는 셋 중 어느 것에도 의존하지 않는다. `ANALYSIS_MODE=basic`으로 두 방식을 비교할 때도 쓴다.

이 단계는 아래 순서로 나눠 진행한다. 각 하위 단계도 계획 → 승인 → 구현 → 확인 순서를 따른다.

#### 2-1. AWS 계정 준비 (사람이 직접 한다)

Claude Code는 체크리스트와 IAM 정책 JSON만 작성한다.

- [x] 프로젝트 계정에서 Anthropic 모델 사용 목적 양식(use case) 제출
  - 제출 전에는 Converse 호출 시 `ResourceNotFoundException: Model use case details have not been submitted for this account`가 난다. 제출 후 반영까지 최대 15분 걸린다
- [x] 0단계 IAM 사용자(`ubi-aiops`)의 인라인 정책 `ubi-aiops-bedrock-invoke`에 Haiku 4.5 문장 3개 추가 (기존 Nova 문장 3개 유지). 구조는 `docs/stage0-setup.md` 2번 정책과 같고, ARN의 모델 ID만 `anthropic.claude-haiku-4-5-20251001-v1:0`(프로파일은 `global.` 접두어)로 바꾼다
  - 별도 IAM 사용자를 만들지 않고 키를 하나로 쓴다 (2026-12-11 결정). 그래서 에이전트 키로도 Haiku를 호출할 수 있다. "Haiku는 LiteLLM을 거쳐서만 호출한다"는 권한이 아니라 Holmes에 키를 주지 않는 것과 에이전트 코드가 Haiku를 부르지 않는 것으로 지킨다
  - Converse API도 권한은 `bedrock:InvokeModel`로 검사한다. LiteLLM이나 Holmes가 스트리밍(`ConverseStream`)을 쓰면 `bedrock:InvokeModelWithResponseStream`이 추가로 필요하다
  - 2-2 확인 결과: LiteLLM은 일반 요청을 `/converse`, `stream=true` 요청만 `/converse-stream`으로 보낸다. Holmes `/api/chat`의 기본값은 스트리밍이 아니므로 지금 권한으로 충분하다 (2-3에서 실제 호출로 다시 확인)

**완료 조건:** 모니터링 VM에서 AWS CLI로 Haiku 4.5 Converse 호출 1회 성공

**결과:** 2026-12-11 완료. 모니터링 VM에서 `global.anthropic.claude-haiku-4-5-20251001-v1:0` Converse 호출 성공 (입력 23, 출력 79 토큰, 지연 900ms)

#### 2-2. LiteLLM 마스킹 프록시

**에이전트 레포에 만들 것 (`llm_proxy/`)**
1. 프록시 설정: 모델 이름 1개(Haiku 4.5)만 노출, 리전 ap-northeast-2, 마스터 키는 환경 변수
2. 마스킹 hook: 요청의 모든 메시지(도구 결과 포함)를 `config/masking.yaml` 규칙으로 마스킹한다. 마스킹 중 오류가 나면 요청을 막는다. PoC에 있던 요청 캡처 코드는 넣지 않는다
3. 요청·응답 본문을 로그나 DB에 남기지 않는 설정
4. `config/masking.yaml`에 이메일 규칙 추가
5. 테스트: hook 단위 테스트 (가짜 민감정보가 마스킹되는지, 오류 시 막는지)
6. LiteLLM 전용 이미지 (`llm_proxy/Dockerfile`): `python:3.12-slim`에 버전을 고정한 `litellm[proxy]`를 pip로 설치하고 hook, 프록시 설정, `config/masking.yaml`을 넣는다 (공식 이미지는 쓰지 않는 DB 도구까지 들어 있어 크고 취약점 검사에 걸리기 쉽다). 에이전트와 **별도 이미지, 별도 컨테이너**다
   - 왜: 마스킹 규칙을 에이전트(1단계 방식)와 LiteLLM이 같은 커밋에서 함께 가져가므로 두 경로의 규칙이 어긋나지 않는다. 공식 이미지에 파일을 마운트하는 방식은 infra 레포에 `masking.yaml` 사본이 생겨서 쓰지 않는다 (2026-12-11 결정)
7. `Jenkinsfile`: 같은 파이프라인에서 이미지 2개를 다룬다 (Job을 새로 만들지 않음)
   - PR·main: Test에 hook 테스트 포함
   - main: **바뀐 이미지만** 빌드하고 Trivy로 검사한 뒤 git sha 태그로 push한다 (`ghcr.io/pika-chew/dangubi-aiops`, `ghcr.io/pika-chew/dangubi-aiops-litellm`)
     - 판단: infra 파일에 기록된 이미지 태그(= 그 이미지를 빌드한 커밋)와 지금 커밋을 이미지별 경로로 `git diff` 한다 (Plan Images 단계)
     - 에이전트 경로: `Dockerfile`, `requirements.txt`, `app/`, `prompts/`, `runbooks/`, `config/` / LiteLLM 경로: `llm_proxy/`, `app/masking.py`, `config/masking.yaml`. 공용 마스킹 파일이 바뀌면 둘 다 빌드한다
     - infra에 값이 없거나 기록된 커밋을 찾을 수 없으면 그 이미지는 빌드한다. 문서·테스트만 바뀌면 빌드와 infra 갱신을 건너뛴다
     - 왜: 안 바뀐 이미지까지 다시 만들면 digest가 바뀌어 다음 배포 때 컨테이너가 쓸데없이 재시작되고, 안 바뀐 이미지의 새 CVE 때문에 다른 이미지 배포가 막힐 수 있다 (2026-12-11 결정)
   - Sync Infra: `ai_analyzer_image.yml`에 `ai_litellm_image`를 추가해 두 이미지 값을 한 커밋으로 기록한다. 빌드하지 않은 이미지는 기존 값을 그대로 둔다
   - Slack 결과 알림에 이미지별로 "새로 반영 / 유지(사유)"를 표시한다
   - LiteLLM 이미지에서 Trivy CRITICAL이 나오면 base 이미지 버전 조정 또는 예외 처리를 그때 함께 정한다

**완료 조건**
- [x] `pytest` 통과
- [x] 로컬에서 프록시를 띄워 가짜 민감정보가 든 요청을 보내면, Bedrock으로 나가는 요청에 원문이 0건이다

**결과:** 2026-12-11 완료 (PR #2)
- `pytest` 256개 통과 (hook 테스트 14개 포함)
- 로컬 프록시(개인 계정 키)로 가짜 민감정보 7종을 보냄 → Bedrock 요청 본문과 프록시 로그에 원문 0건
- 마스터 키 없이 호출하면 401, 채팅이 아닌 요청(임베딩)은 차단되고 Bedrock 호출 0건
- main 빌드 성공: GHCR에 이미지 2개, infra `ai_analyzer_image.yml`에 `ai_analyzer_image`·`ai_litellm_image` 반영. 바뀐 쪽만 빌드하는 판단은 커밋별로 시뮬레이션해서 확인 (문서만 → 둘 다 유지, 마스킹 규칙 → 둘 다 빌드, 프록시만 → LiteLLM만)
- 모니터링 VM 배포(playbook 적용)는 하지 않았다. Holmes까지 붙인 뒤 2-6에서 한 번에 한다
- 트러블슈팅: Gitleaks가 README 예시의 curl 인증 헤더를 시크릿으로 오탐 → README는 환경 변수 방식으로 바꾸고, 이전 커밋 위치는 `.gitleaksignore`에 사유와 함께 예외 등록

#### 2-3. Holmes 설정

**에이전트 레포에 만들 것 (`holmes/`)**
1. Holmes 설정 파일 (`holmes/`의 파일은 로컬 테스트용 원본이다. 운영용은 2-6에서 infra 템플릿으로 옮긴다)
   - 모델 주소 = LiteLLM 프록시. Holmes에는 AWS 키를 주지 않고 `AWS_EC2_METADATA_DISABLED=true`를 설정한다
   - Holmes에 들어 있는 Prometheus 도구와 Loki 도구만 켠다 (주소는 2.2의 서비스 이름)
   - 기본으로 켜지는 나머지 도구(bash, internet, connectivity_check, kubernetes/*, skills 등)는 모두 끈다
   - `max_steps` 한도, API 키(`HOLMES_API_KEY`)
2. 조사 지시문 (`prompts/holmes_investigation.md`): 도구로 직접 조회하는 순서(규칙 → 메트릭 흐름 → 로그), 알람 라벨과 로그 라벨의 대응, 4.3 형식의 JSON 답 형식, 근거 규칙, 쓰기 명령 금지
   - 전달 방식 (2-4에서 구현): 에이전트가 요청마다 `additional_system_prompt` = 이 파일 + `prompts/environment.md`, `ask` = 알람 내용 + 런북으로 보낸다. 모델은 이전 요청을 기억하지 않으므로 환경 설명은 매 요청에 들어간다
   - JSON 형식, 근거 규칙, 명령어 규칙은 `prompts/system.md`(1단계)와 같아야 한다. 같은 `analysis.py`로 답을 검사하기 때문이다. 한쪽을 고치면 다른 쪽도 함께 고친다
3. 로컬 실행용 compose와 테스트 스크립트: LiteLLM(2-2 이미지) + Holmes(공식 이미지). Holmes 포트는 `127.0.0.1`에만 연다. Prometheus·Loki는 SSH 터널(`ssh -N -L 9090:localhost:9090 -L 3100:localhost:3100 ...`)로 붙고, 컨테이너에서는 `host.docker.internal`로 접근한다

**공식 문서·이미지로 확인한 것 (2026-12-11, HolmesGPT 0.49.0)**
- 이미지: `us-central1-docker.pkg.dev/genuine-flight-317411/devel/holmes:0.49.0` (공식 compose가 쓰는 이미지, 태그 존재 확인). 기본 진입점은 CLI라서 서버는 `python -u server.py`로 실행한다
- 포트 5050, 상태 확인 `GET /healthz`. 조사 요청은 `POST /api/chat` (보냄: `ask`, `additional_system_prompt`, `response_format` / 받음: `analysis`, `tool_calls`, `metadata`)
- `HOLMES_API_KEY`를 설정하면 `/healthz`·`/readyz` 외 모든 요청에 `X-API-Key` 헤더가 필요하다 (없으면 401)
- 모델 연결: `OPENAI_API_BASE`(LiteLLM 주소), `OPENAI_API_KEY`(LiteLLM 마스터 키), 모델 이름 `openai/haiku`
- `/api/chat`은 기본이 스트리밍이 아니다 (`stream` 기본값 false)
- `max_steps` 기본값은 100이다. 비용·시간 상한으로 10을 쓴다
- Prometheus 도구 `prometheus/metrics`: 도구는 모두 조회(규칙·메트릭 이름·라벨·시리즈 조회, instant·range 쿼리). 쿼리 시간 한도 설정 가능 (기본 20초, 최대 180초)
- Loki 도구 `grafana/loki`: Grafana 없이 `api_url`로 Loki에 직접 붙는다. 문서에는 `fetch_pod_logs`만 나오지만, 0.49.0 코드의 실제 도구는 LogQL 범용 조회 `grafana_loki_query`라서 VM journal, 컨테이너 로그도 조회할 수 있다 (기본 최근 7일, 최대 100줄. 실제 조회는 터널을 연 뒤 확인)
- 기본으로 켜지는 도구(설정 없이 띄워 `GET /api/info?detail=full`로 확인): `bash`, `internet`, `connectivity_check`, `skills`, `kubernetes/logs`, `core_investigation`. 앞의 5개와 Holmes 기본 켜기 목록에 있는 `kubernetes/core`, `robusta`는 `enabled: false`로 끈다. `core_investigation`(TodoWrite)은 메모리 안의 조사 할 일 목록 도구라 켜 둔다
- 적용 결과: 켜진 도구는 `prometheus/metrics`, `grafana/loki`, `core_investigation` 3개뿐이다

**완료 조건**
- [x] 로컬에서 SSH 터널로 실제 Prometheus·Loki에 붙인 Holmes가, 과거 알람 1건을 조사해 JSON 답을 낸다
- [x] 조사 중 호출된 도구가 켠 도구뿐이다 (응답의 `tool_calls`와 Holmes 로그로 확인)
- [x] LiteLLM 로그에 `masking_done`이 남고, Bedrock 요청이 `/converse`로 나간다 (스트리밍이면 IAM 권한 추가)
- [x] Holmes 컨테이너 환경 변수에 AWS 키가 없다

**결과:** 2026-12-12 완료 (로컬, 개인 계정 키)
- 대상: 2026-12-10 `KubePodCrashLooping` (`dangubi/sync-*`, 컨테이너 `dangubi-sync`). Loki에 `load config: VAULT_ADDR: required`가 반복되는 알람
- 원인을 맞힘: "VAULT_ADDR 환경 변수가 없어 시작 시 설정 로드 실패 → 반복 재시작", confidence 높음. 근거에 실제 로그 문구와 재시작 횟수(3→4→5)를 인용했다
- 20.5초, 도구 8회(규칙 조회, range·instant 쿼리, 메트릭 이름 조회, Loki 조회 2회). 켠 도구 외 호출 없음
- Bedrock 호출 4회, 입력 약 70K(그중 캐시 약 50K)·출력 약 2K 토큰, Holmes 추정 비용 약 $0.04/건. 프롬프트 캐싱은 따로 설정하지 않았는데 적용되어 있었다
- `parse_analysis` 통과, 명령어 3개 모두 읽기 전용 검사 통과
- Bedrock 요청 경로: 가짜 키 실험에서 오류 메시지의 주소가 `/converse`였다 (Holmes `/api/chat`은 스트리밍이 아님). IAM 권한 추가 불필요. 성공한 요청은 LiteLLM 로그에 Bedrock 주소가 남지 않는다
- 남은 점: 답 앞에 설명 문장과 ```json 블록이 붙는다 (지시문은 "JSON만"). 검사기가 JSON을 꺼내므로 동작에는 문제없다. 2-4에서 `response_format` 사용 여부를 정한다

#### 2-4. 에이전트 수정

**에이전트 레포에 만들 것**
1. `config.py`: `ANALYSIS_MODE`, `HOLMES_URL`, `HOLMES_TIMEOUT_SECONDS`, Holmes API 키 (4.1)
2. `holmes_client.py`: Holmes HTTP API 호출, 시간 한도, 답과 도구 호출 수·토큰 수 추출
3. `pipeline.py`: `ANALYSIS_MODE=holmes`이면 Holmes를 먼저 호출한다. 호출 실패, 시간 초과, `analysis.py` 검사 실패 중 하나면 1단계 방식으로 전환하고 사유를 기록한다
4. `slack.py`: 하단에 분석 방식과 도구 호출 수 표시 (4.3)
5. 로그: Holmes 호출 결과(성공·실패 사유, 소요 시간, 도구 호출 수, 토큰 수)
6. 테스트: Holmes 응답 모의 객체로 정상, 시간 초과, 형식 오류, 쓰기 명령 포함 경우를 각각 확인하고, `basic` 모드가 Holmes를 부르지 않는지 확인

**결정 (2026-12-12)**
- `ANALYSIS_MODE` 코드 기본값은 `basic`. Holmes 배포(2-6) 전에 이 이미지가 VM에 올라가도 동작이 바뀌지 않게 하고, 운영은 infra env 파일에서 `holmes`로 켠다. `holmes` 모드는 `HOLMES_API_KEY`가 없으면 시작하지 않는다
- Holmes에 보내는 질문 글(알람 + 런북)도 에이전트가 마스킹한다. LiteLLM이 Bedrock 요청을 마스킹하지만, Holmes 자체 로그에 원문이 남지 않게 하는 이중 방어다
- `response_format`(JSON 강제)은 쓰지 않는다. 검사기(`parse_analysis`)가 앞뒤 설명 문장이 붙은 답에서도 JSON을 꺼낸다. Bedrock의 JSON 강제는 내부적으로 도구 호출을 써서 Holmes의 도구 호출과 섞일 수 있다. 2-5에서 형식 오류가 실제로 나오면 다시 본다
- Holmes 답은 데이터 조회 도구 성공이 0회면 확신도를 "낮음"으로 내린다 (1단계의 "자료 없으면 낮음"과 같은 규칙). TodoWrite(조사 할 일 메모)는 조회 횟수에서 뺀다
- Slack 하단에 Holmes 성공 시 모델 이름은 넣지 않는다. Holmes 응답에 모델 이름이 없고, LiteLLM 뒤의 모델은 infra 설정이 정한다

**완료 조건**
- [x] `pytest` 통과 (Holmes, Bedrock, Slack 모두 모의)
- [x] `ANALYSIS_MODE=basic`에서 1단계와 같은 메시지가 나온다

**결과:** 2026-12-12 완료
- `pytest` 295개 통과 (2-4에서 39개 추가: 설정 4, Holmes 클라이언트 16, 파이프라인 14, Slack 하단 5)
- `app/holmes_client.py`: 질문 글 만들기, `POST /api/chat` 1회(연결 5초·응답 `HOLMES_TIMEOUT_SECONDS`), 답·데이터 도구 수·조사 전체 토큰 합계 추출. 실패는 예외 없이 사유로 돌려준다 (시간 초과, 연결 실패, 401, HTTP 오류, 응답 형식 오류)
- `pipeline.py`: holmes 모드에서 Holmes → 검사 → 실패 시 기본 분석 전환. Holmes 쪽 예상 못 한 오류도 전환 사유로 처리
- Slack 하단: `Holmes 조사 · 도구 N회 · 입력 … / 출력 … 토큰` / `Holmes 실패(사유) → 기본 분석 · <모델> · …` / basic은 1단계와 같음 (테스트로 글자 단위 비교)
- `holmes/ask_local.py`도 같은 `holmes_client` 코드를 쓴다. 실제 Holmes와 함께 돌리는 확인은 2-5에서 한다

#### 2-5. 로컬 통합 테스트

1. 로컬에서 에이전트, Holmes, LiteLLM을 함께 띄우고 Prometheus·Loki는 SSH 터널로 연결한다 (실행 방법은 README에 추가)
2. 실제로 났던 알람 3~5건을 두 모드로 각각 분석해 결과를 비교한다 (원인 정확도, 지연, 토큰·비용)
3. Holmes 컨테이너를 끈 상태에서 알람을 보내 비상용 분석으로 전환되는지 확인한다

**완료 조건**
- [x] 비교 결과표가 있다
- [x] Holmes를 끈 상태에서도 Slack 메시지가 나간다

**결과:** 2026-12-12 완료 (개인 AWS 계정, Slack 테스트 채널)

시험 알람: 최근 3일 동안 실제로 울린 알람 5건을 같은 라벨로 다시 보냈다. 정답은 Prometheus·Loki를 직접 조회해 미리 정했다.

| # | 알람 | 실제 원인 (정답) | 성격 |
|---|---|---|---|
| 1 | KubePodCrashLooping | 환경 변수 `VAULT_ADDR` 누락. 로그에 `load config: VAULT_ADDR: required` | 로그 한 줄로 끝남 |
| 2 | KubeDeploymentReplicasMismatch | 오브젝트 스토리지(Swift) 백엔드 장애로 저장 요청이 503 → collector 파드 NotReady | 로그 추적 |
| 3 | KubePodNotReady (Pending) | 노드가 cordon되며 postgres 파드가 종료되고, 새 파드가 스케줄되지 않음. 스케줄 불가 이유는 메트릭·로그에 없음 | 다른 대상(노드)을 봐야 함 + 자료 부족 |
| 4 | NodeDiskAlmostFull | 30분 안에 사용률 73% → 95% 급증. 무엇이 채웠는지는 메트릭·로그로 알 수 없음 | 자료 부족을 인정해야 함 |
| 5 | KubePodRunningNotReady | 노드가 Ready=Unknown이 되어 그 노드의 파드들이 함께 실패 | 다른 대상(노드)을 봐야 함 |

비교 결과 (Holmes는 프롬프트 수정 후 기준):

| # | Holmes (Haiku 4.5) | basic (Nova 2 Lite) |
|---|---|---|
| 1 | ✅ 정답 | ✅ 정답 |
| 2 | ✅ 정답 (Swift 503까지. 그 원인인 Swift 디스크 가득 참까지는 못 감) | ✅ 정답 (같은 수준) |
| 3 | ✅ 노드 cordon → 파드 종료 → Pending. 스케줄 이유는 "부족한 자료"로 | ⚪ "Pending 상태임" (증상만 다시 말함. 로그 0줄) |
| 4 | ✅ 급증 시점, 원인 파일은 "du 필요"로 | ❌ 남은 공간 4.9%를 사용률로 읽고 "조건 불만족, 설정 오류 가능성", 확신도 높음 |
| 5 | ✅ 노드 Ready=Unknown이 원인, 파드 쪽 연결 끊김은 증상 | ❌ "네트워크·IP 할당 문제"라는 일반론 |
| 정답 | **5/5** | **2/5** |
| 시간 (1건) | 19~36초 | 2~4초 |
| 도구 호출 | 6~12회 | 없음 (정해 둔 쿼리 1벌) |
| 토큰 (입력, 캐시 포함) | 9만~38만 (60~80%가 캐시) | 3천~1.5만 |
| 비용 (1건) | 약 $0.04~0.12, 평균 약 $0.07 | 약 $0.001 |

- 쉬운 알람(1, 2)은 두 방식이 같다. 차이는 다른 대상이나 다른 시간대를 봐야 하는 알람(3~5)에서 난다. basic은 정해 둔 쿼리 결과만 받으므로 노드 상태를 볼 수 없다.
- 결론: 기본은 Holmes, 실패 시 basic이라는 2단계 구조를 유지한다. 비용은 1건 몇 센트이고 정답률 차이가 크다.
- Holmes 답의 수치와 시각은 대부분 실제 값과 맞았다. 틀린 예: 노드 상태가 바뀐 시각을 알람 발생 시각으로 적음 (실제보다 약 15분 늦음).

프롬프트 수정 (`prompts/holmes_investigation.md`): 처음 결과는 3번 부분 정답, 5번 오답(파드 쪽 연결 끊김을 원인으로 보고 확신도 높음), 4번은 원인을 못 찾았는데 "부족한 자료"가 비어 있었다. 두 규칙을 넣고 3~5번을 다시 보내 모두 정답이 됐다.
- 조사 방법 4: 파드·워크로드 알람이면 그 파드가 있던 노드의 Ready, cordon 상태와 같은 노드의 다른 파드를 확인한다. 함께 실패했으면 원인은 노드다
- 근거 규칙: 증상만 확인하고 원인을 못 찾았으면 그렇게 밝히고, 원인을 찾는 데 필요한 자료를 missing에 적는다

대체 경로:

| 상황 | Holmes 실패 사유 (Slack 하단에도 표시) | 감지까지 | 결과 |
|---|---|---|---|
| Holmes 컨테이너 중지 | `연결 실패: ConnectError` | 2초 | 기본 분석으로 Slack 전송 |
| LiteLLM만 중지 | `HTTP 500: litellm.InternalServerError ... Connection error.` | 17초 (Holmes가 다시 시도) | 기본 분석으로 Slack 전송 |

그 밖에 확인·수정한 것:
- 형식 오류 1회: 첫 시도에서 Holmes 답이 JSON 검사에서 떨어져 기본 분석으로 넘어갔다 (같은 알람을 다시 보내면 통과). 원문이 남지 않아 이유를 알 수 없었으므로, 검사에서 떨어진 답은 `analysis unparsed` 로그에 실패 이유·위치와 앞뒤 200자를 남기게 했다. 이후 Holmes 9회는 모두 통과. `response_format`은 계속 쓰지 않는다 (2-4 결정 유지)
- Slack 제목의 대상: K8s 알람에 수집기 주소(`kube-state-metrics...:8080`)가 나와 `namespace/객체 이름`으로 바꿨다 (4.3)
- 읽기 전용 검사: 모델이 낸 명령어 중 일부가 실제로 걸러졌다 (Holmes 4번에서 처음 2개·수정 후 1개, basic 4·5번에서 3개). Slack에는 통과한 것만 나갔다
- `HOLMES_API_KEY`는 직접 정하는 값이라 Holmes 컨테이너와 에이전트 `.env`의 값이 달라지기 쉽다. 다르면 401로 매번 기본 분석으로 넘어간다 (README에 기록)
- `pytest` 314개 통과 (2-5에서 19개 추가)

#### 2-6. infra 반영 (`infra-drafts/` → 승인 후 infra 레포)

1. `roles/monitoring/defaults/main.yml`: Holmes·LiteLLM 이미지와 설정 변수
2. `roles/monitoring/templates/docker-compose.yml.j2`: `holmes`, `litellm` 서비스 추가 (`logging: *journald`, `restart: unless-stopped`, `mem_limit`, 호스트 포트 열지 않음, 기존 서비스 수정 없음)
3. env 파일 템플릿 (0600, `no_log: true`): LiteLLM에는 AWS 키와 마스터 키를 넣는다. Holmes에는 API 키와 LiteLLM 마스터 키만 넣는다. 에이전트에는 Holmes API 키를 추가한다
4. `inventory/group_vars/monitoring/vars.yml`: `vault_` 변수 참조, `alloy_journal_containers`에 `holmes`, `litellm` 추가
5. `vault.yml`에 추가할 **키 이름 목록만** 안내
6. LiteLLM은 2-2의 GHCR 이미지(`ai_litellm_image`)를 쓴다. 기존 GHCR 읽기 토큰으로 새 패키지를 받을 수 있는지 확인한다
7. Holmes는 버전을 고정한 공식 이미지를 쓰고, 설정 파일은 Ansible 템플릿으로 렌더링한다 (`prometheus.yml.j2`와 같은 방식)

**완료 조건**
- [x] `ansible-playbook playbooks/monitoring.yml --ask-vault-pass` 후 세 컨테이너가 뜨고, 기존 모니터링 컨테이너는 재시작되지 않는다
- [x] 모니터링 VM에서 테스트 알람을 보내면 AI 채널에 `Holmes 조사 · 도구 N회` 메시지가 온다
- [x] Holmes 컨테이너를 멈추면 `기본 분석` 메시지가 온다

**결과:** 2026-12-12 완료 (infra PR #60)
- `infra-drafts/`는 만들지 않고 infra 레포 작업 브랜치에서 바로 작업했다 (1단계와 같은 방식, 2026-12-12 결정)
- 구성

  | | holmes | litellm |
  |---|---|---|
  | 이미지 | 공식 `holmes:0.49.0` (digest 고정, `ai_holmes_image`) | `dangubi-aiops-litellm` (AIOps Jenkins가 `ai_litellm_image` 기록) |
  | 실행 사용자 | nobody(65534). 공식 이미지는 root로 뜨지만 쓰는 파일이 없어 비루트로 돌린다 (로컬에서 조사까지 확인) | 10003 |
  | 메모리 한도 | 1g (대기 약 380MB) | 768m (대기 약 390MB) |
  | 호스트 포트 | 없음 | 없음 |
  | 설정 | `templates/holmes-config.yaml.j2`(0644) + `holmes.env.j2`(0600) | `litellm.env.j2`(0600) |

- 키: AWS 키(`ubi-aiops`)는 에이전트와 LiteLLM에만 있다. 새 시크릿은 `vault_ai_holmes_api_key`(에이전트→Holmes), `vault_ai_litellm_master_key`(Holmes→LiteLLM)
- 되돌리기: infra `ai_analyzer_analysis_mode: basic`으로 바꾸고 playbook을 실행하면 Holmes를 부르지 않는다
- 배포: playbook `failed=0`, 기존 모니터링 컨테이너 5개는 재시작되지 않음. 모니터링 VM 메모리는 15GB 중 사용 1.9GB라 여유 충분
- 확인: Holmes 설정 로드(`openai/haiku`), nobody 실행, Holmes에 AWS 키 없음, 테스트 알람 2건(Holmes 조사 / Holmes 중지 시 기본 분석) 모두 AI 채널 전송
- 첫 실제 알람: 배포 직후 계속 울리던 `NodeDiskAlmostFull`(os-cmp1 외 1건)을 Holmes가 분석해 보냈다. 원인을 단정하지 않고 du 등을 "부족한 자료"로 적은 것은 맞았지만, **남은 공간 %를 사용률로 읽었다** (6장)
- 함께 고친 것: infra terraform 파이프라인이 5분 주기 스캔(Branch indexing)으로 시작될 때 잡 설정의 경로 필터를 거치지 않아, AIOps 이미지 커밋(ansible만 변경)마다 AWS Plan까지 돌았다. Jenkinsfile에 `Detect Changes` stage를 넣어 `terraform_aws/` 변경이 없으면 건너뛴다 (infra PR #59)

#### 2-7. 운영 관찰

- 일정 기간(기간은 그때 정한다) Holmes 모드로 운영하면서 알람별 지연, 토큰·비용, 비상용 분석 전환 횟수와 사유를 기록한다
- 결과를 보고 한도값(`max_steps`, `HOLMES_TIMEOUT_SECONDS`)을 조정한다

**프롬프트 조정 (2026-12-13, 로컬 테스트)**

- 고친 것
  - 조사 범위: 알람 발생 6시간 전 ~ 발생 후 30분(아직 안 지났으면 지금). 그 안에서 어느 구간을 어떤 간격으로 볼지는 모델이 정한다 (단계별 조회 지시를 넣지 않았다. 기본 방식은 ±10분 그대로). 한 번에 받는 데이터 양은 Holmes가 줄여준다 (시계열당 최대 500점)
  - 알람 값 읽는 법: `environment.md`에 NodeDisk·NodeMemory 알람 값이 남은 % 라는 표를 넣었다 (6장의 오독 문제)
  - 데이터 흐름: `environment.md`를 실제 구성에 맞췄다 (collector는 SQS → S3 → Swift까지, DB 적재는 cronjob dailyJob, sync는 outbox → DynamoDB, DB는 PostgreSQL 하나). dailyJob은 아직 개발 중이라는 점도 적었다
  - 시각 표기: Holmes 근거에 Unix 시각 숫자가 그대로 나와서, KST `HH:MM`으로 쓰게 했다
- 테스트: 실제 알람 3건(2-5의 3·4번, 운영 첫 알람 os-cmp1)을 두 방식으로 보내 테스트 채널에서 확인

| 방식 | 알람 | 결과 | 2-5 대비 |
|---|---|---|---|
| 기본 | 4번 디스크 (남은 4.9%) | 남은 공간 4.9%로 조건 충족이라고 바르게 읽음 | ❌ → ✅ |
| 기본 | os-cmp1 | 남은 공간 1.7% → 12.6% 방향은 맞음. 원인 문장은 "사용량 급증"이라 근거와 어긋남 | (새 사례) |
| Holmes | 4번 디스크 | 5분 만에 남은 26.9% → 4.95% 급감, 원인 후보 nova 이미지 캐시(확신도 보통). 도구 8회, 22초 | ✅ 유지 |
| Holmes | os-cmp1 | 다른 노드와 비교, 몇 시간 전 디스크 I/O까지 조회. 원인 후보 이미지 캐시(확신도 보통). 도구 17회, 62초, LLM 요청 약 9회 | (새 사례) |
| Holmes | 3번 Pending | worker-4 "네트워크 분할"로 단정(확신도 높음) | ✅ → ⚠️ |

- 3번 퇴보 원인: 넓어진 범위에서 Alloy clustering의 memberlist "Suspect" 로그를 근거로 썼다. 이 로그는 11-27 장애 시험에서 본 clustering 오탐과 같은 종류이고, clustering은 이미 없앴다 (GitOps PR #92). 사례 하나에 맞춘 규칙(예: "cordon은 사람 작업일 수 있다")은 조사를 좁힐 수 있어 넣지 않고, 운영에서 반복되는지 본다
- 남은 공간·사용률 병기("남은 13% (사용률 87%)") 형식은 세 결과 모두 따르지 않았다. 오독은 없어서 더 강하게 지시하지 않았다
- 비용: Holmes 알람당 약 $0.05~0.10 (2-5 약 $0.07과 비슷)
- `max_steps`: 10 유지. 5건 모두 한도 전에 결론을 냈고, 가장 많이 쓴 os-cmp1도 더 조회한다고 답이 나오는 경우가 아니었다 (디렉터리별 용량은 du로만 알 수 있음). 운영 로그 `holmes called`의 `tool_calls`를 보다가 한도에 닿는 알람이 나오면 올린다

**하지 않을 것:** 서버·클러스터에 직접 묻는 도구(kubectl, ssh 등), CloudWatch 도구(3단계), Holmes 자체 Slack 연동(Robusta SaaS 필요), 상태를 바꾸는 모든 도구

#### 2-8. 평가 세트

**목표:** 런북·프롬프트·코드·모델을 바꿀 때마다 같은 과거 알람으로 다시 조사시켜, 나아졌는지(그리고 다른 사례가 나빠지지 않았는지)를 점수로 확인한다. 2-7에서 범위를 넓혀 디스크는 좋아지고 Pending은 퇴보한 일을 배포 전에 잡기 위해서다.

1. `evals/cases/*.yaml`: 사례 1건 = 실제 알람(라벨, startsAt, 당시 규칙 식) + Grafana로 확인한 정답 + 자동 채점 기준
2. `evals/score.py`: 자동 채점 (외부 호출 없음, LLM 채점 없음). 원인 문장은 따로 판정해 `<결과>.judgments.yaml`에 1/0과 이유로 남긴다
3. `evals/run.py`: `ask_local.py`와 같은 코드로 로컬 Holmes에 보내고 결과 표를 남긴다
4. 사례는 `tune`(고칠 때 보는 것)과 `holdout`(확인에만 쓰는 것)으로 나눈다. 특정 사례에만 맞춘 수정을 걸러내기 위해서다

**완료 조건**
- [x] `pytest`에서 사례 파일 형식과 채점 규칙 테스트 통과
- [x] `python -m evals.run --label baseline --repeat 3` 결과를 `evals/results/`에 커밋
- [x] 기준 점수를 아래 표에 기록

**처음 사례 (2026-12-14~15 검증, 6건 모두 tune)**

| id | 알람 | 정답 요약 | 운영 리포트가 틀린 점 |
|---|---|---|---|
| disk-os-cmp1-0355 | NodeDiskAlmostFull os-cmp1 `/` | 19:40 남은 12.05→11.50% (약 2.7GB 사용). 아직 회복 전 | 시각·용량·방향 |
| disk-os-cmp1-0755 ~ 1955 (4건) | 같은 알람의 4시간마다 재분석 | 위 + 04:01 남은 11.49→14.38% (약 14.2GB 해제). 알람 시각 21:18에는 변화 없음 | 변화를 알람 시각에 일어났다고 씀, 결론이 매번 바뀜 |
| pending-pg1 | KubePodNotReady dangubi-postgresql-1 | 18:40 worker-4 cordon → replica 종료 → WAL local PV라 다른 노드로 못 감 → Pending | "네트워크 분할"로 단정 (확신도 높음) |

- 2-5의 5건은 당시 알람의 라벨과 startsAt이 남아 있지 않아 넣지 않았다. 확인되면 `holdout`으로 추가한다
- 디스크 사례의 규칙 식은 당시 식(남은 공간 < 15%)이다. 지금 식(os-cmp는 < 7%)을 넣으면 "조건 불만족"으로 읽힌다
- 사례의 `analyzed_at`(원래 리포트 시각)은 아직 질문 글에 들어가지 않는다 (운영 코드에 분석 시각이 없음). 그래서 기준 실행은 운영에서 재분석 시각이 틀린 상황을 그대로 재현한다. 2-9에서 분석 시각을 넣은 뒤 다시 돌려 비교한다
- 12-11~12 사례는 Prometheus 보존 기간(30일) 때문에 2027-01-10 무렵부터 다시 돌릴 수 없다

**결과:** 2026-12-15 기준 실행 (`evals/results/2026-12-15-1005-baseline.md`, 6건 × 3회)

표기: 1 통과, 0 실패. 칸은 통과 수/채점한 수 (시각·용량이 답에 없으면 채점하지 않는다)

| 측정 | 형식 | 시각 | 용량 | 필수 언급 | 금지 표현 | 확신도 | 명령어 | 전 항목 통과 | 원인 판정 | 토큰 (입력/캐시/출력) |
|---|---|---|---|---|---|---|---|---|---|---|
| baseline | 18/18 | 4/12 | 8/8 | 5/18 | 17/18 | 15/15 | 6/18 | 2/18 | 7/18 | 314만 / 232만 / 6만 |

- 원인 판정: 디스크 7/15, Pending 0/3. Claude가 판정했고 사람 검토 전이다 (`evals/results/2026-12-15-1005-baseline.judgments.yaml`, 기준은 `evals/README.md`)
  - 디스크 오답 8회: 한 번에 줄어든 것을 "서서히·지속적으로 쌓임"으로 설명 5회, 아직 회복 전인데 "회복됨" 1회, 지금 규칙으로 읽음 1회, 감소 시각을 틀림 1회
  - 자동 채점이 모두 통과인데 원인은 틀린 경우가 있다 (1155 #1 "서서히 채워져"). 반복되면 금지 표현으로 옮긴다

- Pending 3회 모두 "API 서버 연결 끊김"(1회는 "네트워크 분할")으로 오판, 확신도 높음. cordon·local PV 언급 0회 → 런북으로 고칠 대상
- 디스크 15회 중 du(디렉터리 확인)를 말한 것은 5회. 모두 "현재는 13.7%로 회복"처럼 오늘 값을 섞어 썼다 (분석 시각이 없어서, 2-9 대상)
- 시각 실패 8회는 모두 실제 오류다: UTC 시각을 표기 없이 쓰거나 "12:18 KST"처럼 잘못 붙임, 변화가 없던 시각에 변화를 씀, 분석 시각이 아닌 오늘 시각을 씀
- 평가 환경 차이: Holmes가 `list_prometheus_rules`로 **지금** 규칙(os-cmp 7%)을 읽어, 1회는 "조건(7% 미만) 불만족"이 원인이라고 했고 여러 회가 질문 글의 식(15%)과 다르다고 적었다. 규칙이 바뀐 과거 알람이라 생기는 일이고 운영에서는 생기지 않는다
- 명령어: 걸러진 명령어 대부분이 `du ... 2>/dev/null`이다. 읽기 전용 검사(`app/analysis.py`)가 `2>/dev/null`을 파일 쓰기로 보고 막는다. **운영 Slack에서도 같은 명령어가 빠지고 있다** (운영 코드 문제, 따로 고친다)
- 채점 보정 (같은 답을 다시 채점, Bedrock 호출 없음): 처음 채점은 시각 0/12, 용량 2/10이었다
  - 시각: UTC로 적힌 시각("12:18 UTC")을 KST로 보고 틀렸다고 셌다 → UTC 표기는 KST로 바꿔 보고, 조사 범위 끝(발생 후 30분)도 허용
  - 용량: 실제 값인 사용 중 용량(약 430GB), 24시간 감소량(약 5.6GB), GiB 단위 남은 용량이 답지에 없었다 → 추가. 초당 속도(2 MB/s)를 용량으로 읽던 것 → 제외

---

### 3단계: AWS 알람 연동

**목표:** CloudWatch Alarm도 AI 채널에서 분석한다. 기존 Amazon Q Developer 경로는 건드리지 않는다.

**infra 레포 변경 초안 (`terraform_aws/modules/monitoring`)**
1. SQS 큐 + DLQ, 기존 SNS 토픽(`aws_sns_topic.alarms`)에 SQS 구독 추가, SQS 큐 정책
2. 기존 모듈 스타일을 따른다 (주석, `name_prefix`, 인라인 정책 사용 등)
3. 적용은 기존 Jenkins 파이프라인(PR → Plan → Approve → Apply)으로 한다. 로컬에서 `terraform apply`하지 않는다
4. 큐 URL을 output으로 노출한다

**IAM 정책 추가분 (0단계 IAM 사용자에 내가 직접 추가):** `sqs:ReceiveMessage`, `sqs:DeleteMessage`, `sqs:GetQueueAttributes`(이 큐만), `cloudwatch:GetMetricData`, `logs:StartQuery`, `logs:GetQueryResults`(관련 로그 그룹만)

**에이전트 레포에 만들 것**
1. SQS 롱폴링 워커: 앱 안의 백그라운드 작업으로 실행. SNS로 감싼 CloudWatch 알람 메시지를 파싱. `ALARM` 상태만 처리
2. 허용 목록: `config/aws_alarms.yaml`에 있는 알람 이름만 분석 (기본 경로). 알람 이름은 `ubi-dev-<키>` 형식
3. CloudWatch 조회 도구를 Holmes에 붙인다 (지표: GetMetricData, 로그: Logs Insights, 타임아웃 포함). Holmes 기본 도구, MCP 서버, 직접 만든 읽기 전용 도구 중 무엇으로 붙일지는 이 단계 계획에서 정한다. AWS 읽기 키는 Holmes가 아니라 도구 쪽에만 둔다
4. AWS 알람 1차 컨텍스트: 알람의 지표를 알람 전후 범위로 조회
5. 메시지 링크는 CloudWatch 콘솔 또는 대시보드(`ubi-dev-pipeline`)로

**완료 조건**
- SQS 메시지 파싱 단위 테스트 통과
- 허용 목록에 있는 CloudWatch 알람을 테스트로 발생시키면(`aws cloudwatch set-alarm-state`) AI 채널에 메시지가 온다
- 허용 목록에 없는 알람은 분석하지 않는다
- 기존 Q Developer 알림은 그대로 온다

---

### 4단계: 보조 경로 (평소와 다른 알람)

**목표:** 허용 목록에 없는 알람 중 평소와 다른 것을 찾아 AI 채널로 올린다.

**만들 것**
1. Alertmanager 라우팅 초안: 모든 알람을 별도 엔드포인트(`http://ai-analyzer:8000/webhook/all`)로도 보낸다(`continue: true`). Watchdog은 제외한다. 기본 경로 알람과 겹치지 않게 처리한다
2. 알람 이력 저장 (SQLite): 알람 이름, 라벨, 발생 시각
3. **1차 감지는 코드(통계 규칙)로 한다.** 아래 중 하나라도 맞으면 후보가 된다. 기준값은 모두 설정으로 뺀다
   - 처음 보는 알람: 최근 `ANOMALY_NEW_DAYS`(임시 7일) 동안 같은 알람 이름이 없었음
   - 빈도 급증: 최근 1시간 발생 수가 지난 7일 시간당 평균의 `ANOMALY_FREQ_FACTOR`(임시 5배) 이상
   - 동시 다발: `ANOMALY_BURST_MINUTES`(임시 5분) 안에 서로 다른 알람이 `ANOMALY_BURST_COUNT`(임시 4개) 이상
4. **2차 판단은 AI가 한다.** 후보와 감지 사유를 Bedrock에 보내 "AI 채널에 올릴 만한지"와 분석을 함께 받는다. 올릴 만하지 않다고 판단하면 로그만 남긴다
5. 메시지의 선별 표시를 `보조 경로 (<감지 사유>)`로 한다
6. AWS 알람도 같은 규칙을 적용할 수 있게 구조를 만든다 (허용 목록 밖 알람)

**완료 조건**
- 세 가지 감지 규칙 각각에 대한 단위 테스트 통과
- 테스트 데이터로 "처음 보는 알람"을 만들면 AI 채널에 보조 경로 메시지가 온다
- 평소 자주 울리는 알람은 보조 경로로 올라오지 않는다

---

### 5단계: 운영 (CD, 배포, 자기 감시)

**목표:** 코드 push부터 모니터링 VM 배포까지 자동화하고, 에이전트 자신도 관측한다. (CI는 1단계에서 만든다)

**만들 것**
1. 에이전트 레포 `Jenkinsfile`에 CD 연결: 1단계 CI의 GHCR push 뒤에 infra 레포의 **에이전트 이미지 태그 변수**를 갱신하는 커밋 생성 단계를 추가
   - 기존 Lambda 파이프라인이 `processing-image.auto.tfvars.json`에 digest를 기록하는 방식과 같은 패턴으로 한다
   - 태그를 기록할 파일은 계획 단계에서 제안한다 (예: `ansible/inventory/group_vars/monitoring/ai_analyzer_image.yml`)
2. infra 레포 배포 Job (Jenkins): 태그 파일이 바뀌면 jenkins-vm에서 Ansible을 실행해 배포
   - **에이전트 서비스만** 갱신한다 (`ai-analyzer`만 대상으로 하는 태그 또는 별도 플레이북 제안). 기존 모니터링 컨테이너를 재시작하지 않는다
   - ansible-vault 비밀번호는 Jenkins Credentials로 주입한다
   - 배포 후 `/healthz` 확인, 실패하면 이전 이미지 태그로 롤백
   - 기존 terraform 파이프라인처럼 경로 필터(Included regions)로 해당 파일 변경에만 반응
3. `/metrics` (Prometheus 형식): 수신 알람 수(경로별), 분석 성공·실패 수, Bedrock 호출 지연, 입력·출력 토큰 수, 도구 호출 수, Slack 전송 실패 수, Holmes 조사 지연, 비상용 분석 전환 수(사유별)
   - Holmes·LiteLLM 이미지 갱신 방식(고정 태그를 사람이 올림, 또는 CD 포함)도 이 단계 계획에서 정한다
4. `prometheus.yml.j2`에 `ai-analyzer:8000` 수집 job 추가 초안 (기존 loki job처럼 `*common_labels` 사용)
5. 에이전트용 알람 규칙 초안 (`files/rules/`): `AIAnalyzerDown`(TargetDown과 중복되지 않게 검토), Bedrock 오류율 급증, 토큰 사용량 급증, 비상용 분석 전환 급증(Holmes·LiteLLM 고장 신호)
6. Grafana 대시보드 패널 초안 (에이전트 상태, 토큰 사용 추이)

**완료 조건**
- 에이전트 코드를 push하면 사람 개입 없이 모니터링 VM에 새 버전이 배포된다
- 배포 중 다른 모니터링 컨테이너는 재시작되지 않는다
- 일부러 헬스체크를 실패시키면 이전 버전으로 롤백된다
- Prometheus에서 에이전트 메트릭이 조회되고, 에이전트를 끄면 알람이 기존 채널로 온다

---

## 6. 아직 정하지 않은 것 (진행 중 결정)

- 기본 경로에 넣을 중요 알람 목록 (온프렘 알람 규칙 29개, CloudWatch Alarm 13개 중)
- ~~최종 사용 모델~~ → 정함 (2026-12-11): 조사는 Claude Haiku 4.5, 1단계 방식·비상용 분석은 Amazon Nova 2 Lite
- 4.1 설정값, Holmes `max_steps`, 4단계 감지 기준값의 최종값
- ~~(2단계) LiteLLM 설정 전달 방법~~ → 정함 (2026-12-11): LiteLLM 전용 이미지를 같은 Jenkins 파이프라인에서 빌드 (2-2)
- (2단계 이후) Holmes에 서버·클러스터 조회 도구(kubectl 등)를 줄지. 준다면 읽기 전용 권한 설계 필요
- (2단계 이후) 비상용 분석도 LiteLLM을 거치게 할지 (지금은 Nova를 바로 호출)
- (3단계) CloudWatch 조회 도구를 Holmes에 붙이는 방식
- (2단계 이후) Holmes 조사 과정(조회한 도구, 짧은 판단 근거)을 AI 메시지의 스레드 답글로 남기기. 본문은 지금 양식을 유지하고, 상태를 바꾸는 명령어는 넣지 않는다
- ~~(2-7) 디스크 알람에서 남은 공간 %를 사용률 %로 잘못 읽는 문제. 두 방식 공통이다~~ → 고침 (2026-12-13): `environment.md`에 알람 값 읽는 법 표를 넣었고, 테스트에서 두 방식 모두 바르게 읽음 (2-7)
  - 2-5: Nova가 "4.9%라 조건 불만족, 확신도 높음"으로 오답
  - 2-6 운영 첫 알람: Holmes가 os-cmp1의 남은 공간 변화(약 1% → 12.6%)를 "사용률 12.6% → 1.2%"로 적음
  - 고칠 방향: 환경 설명(`prompts/environment.md`)에 NodeDisk 알람 값은 남은 공간 %라고 명시하고, 1단계 수집 결과에도 값의 의미가 드러나게 한다. 2-7에서 다른 오독 사례와 함께 본다
- 시스템 프롬프트 최종 문구
- 5단계 이미지 태그 파일 위치와 에이전트만 배포하는 Ansible 실행 방식