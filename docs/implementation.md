# AI 알람 분석 에이전트 구현 지시서

이 문서는 Claude Code가 "AI 알람 채널" 에이전트를 단계별로 구현하기 위한 지시서다.
설계 배경과 의도는 별도의 「AI 알람 채널 설계서」에 있고, 이 문서는 **무엇을, 어디에, 어디까지, 어떻게 확인하는지**를 정한다.

---

## 1. 목표 요약

- 기존 알람 채널은 그대로 두고, **미리 선별한 알람만 AI 분석과 함께 받는 Slack 채널(AI 알람 채널)** 을 만든다.
- 에이전트는 모니터링 VM(observability-vm)의 기존 Docker Compose 스택에 서비스 하나로 추가되는 Python 프로그램이다.
- 에이전트가 알람을 받아 메트릭·로그를 모으고, AWS Bedrock을 호출해 원인 후보를 받은 뒤 AI 알람 채널에 올린다.
- 판단은 Bedrock이 하고, 데이터 조회·도구 실행·전송은 모두 에이전트가 한다.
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
| Grafana 외부 주소 | 변수 `grafana_external_url` | defaults |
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

에이전트 포트는 **호스트에 열지 않는다**(같은 네트워크의 Alertmanager만 접근). 로컬 디버깅이 필요하면 `127.0.0.1`에만 바인딩한다.

### 2.3 사람이 채울 정보

| 항목 | 값 |
| --- | --- |
| 에이전트 코드 Git 레포 | `pika-chew/DangUBI_AIOps` |
| 이미지 레지스트리 경로 (GHCR) | `ghcr.io/pika-chew/dangubi-aiops` |
| Bedrock 모델 ID (1차) | Amazon Nova 2 Lite (`global.amazon.nova-2-lite-v1:0`). Claude Haiku 5.5는 현재 계정에서 사용 불가라 나중에 시도 |
| Slack AI 알람 채널 ID | `C0CQ39GJNJD` (앱 이름: `DangUBI AIOps`). 코드에는 넣지 않고 환경 변수 `SLACK_CHANNEL_ID`로 받는다 |
| K8s 로그의 Loki 라벨 이름 | `namespace`, `pod`, `container`, `app`, `node` + 공통 `env="private"`, `cluster="k8s"` (`DangUBI_GitOps/helm/alloy/values.yaml`의 `discovery.relabel "pod_logs"`) |
| Python 버전 | 3.12 |

---

## 3. 기술 스택과 레포 구조

- Python 3.12, FastAPI(웹훅 수신), httpx(HTTP 조회), boto3(Bedrock Converse API, SQS, CloudWatch), Slack Web API(`chat.postMessage`, `chat.update`)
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
│   ├── context/             # Prometheus, Loki, Alertmanager, (3단계) CloudWatch 조회
│   ├── bedrock.py           # Converse 호출, (2단계) 도구 루프
│   ├── tools.py             # (2단계) 도구 정의와 실행
│   ├── masking.py           # Bedrock 전송 전 민감정보 마스킹
│   ├── dedup.py             # 중복 방지
│   ├── slack.py             # AI 채널 메시지 작성·전송
│   ├── sqs_worker.py        # (3단계) AWS 알람 수신
│   └── anomaly.py           # (4단계) 보조 경로 감지
├── prompts/system.md
├── runbooks/                # <alertname>.md, _default.md
├── config/                  # 마스킹 패턴, (3단계) AWS 알람 허용 목록 등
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
| `AGENT_MAX_ITERATIONS` | 3 | (2단계) 도구 루프 최대 반복 |
| `TOOL_MAX_LOOKBACK_MINUTES` | 180 | (2단계) 도구 1회 조회 최대 기간 |
| `TOOL_MAX_RESULT_LINES` | 200 | (2단계) 도구 결과 최대 줄 수 |

### 4.2 마스킹

- 모델 호출이 해외 리전에서 처리될 수 있으므로, **Bedrock에 보내기 전에 로그·라벨의 민감정보를 마스킹**한다.
- 1차 대상: 이메일, 전화번호, 차량 식별자(VIN 등), 위도·경도 좌표, 토큰·키 형태의 문자열.
- 패턴은 `config/` 아래 설정 파일로 관리해 추가할 수 있게 한다. 마스킹 동작은 단위 테스트로 확인한다.

### 4.3 AI 채널 메시지 형식

설계서 4번의 예시 형식을 따른다.

```
[AI 분석] <알람 이름> · <대상>
선별: <기본 경로 | 보조 경로 (사유)> | 발생: <KST 시각> | 심각도: <severity>

원인 후보
<가장 유력한 원인>

근거
- <근거 1~3개>

확인 명령어
- <설명>: <읽기 전용 명령어 또는 쿼리>

링크: <Grafana 대시보드> | <기존 채널 원문 또는 콘솔>
```

- 링크의 Grafana 주소는 infra 레포의 `grafana_external_url` 값을 환경 변수로 받아 쓴다.
- 분석에 실패하면 메시지를 버리지 않고, 알람 요약과 함께 "AI 분석 실패(사유)"를 올린다.
- 메시지 하단에 사용 모델, 입력·출력 토큰 수, (2단계부터) 도구 호출 횟수를 작게 표시한다.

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

### 2단계: 도구 루프

**목표:** Bedrock이 자료가 부족하다고 판단하면 에이전트가 도구를 실행해 추가 자료를 준다.

**만들 것**
1. 도구 3개 (이름은 아래를 기본으로 하되 더 나은 이름 제안 가능)

   | 도구 | 입력 | 동작 |
   | --- | --- | --- |
   | `query_prometheus` | PromQL, 조회 기간(분) | Prometheus 범위 조회 |
   | `query_loki` | LogQL, 조회 기간(분), 최대 줄 수 | Loki 로그 조회 |
   | `get_active_alerts` | 조회 기간(분) | Alertmanager 현재 활성 알람 목록 |

2. Converse API `toolConfig`로 도구 정의 전달, 응답에 `toolUse`가 있으면 실행 후 `toolResult`로 재호출하는 루프
3. 제한: `AGENT_MAX_ITERATIONS`, `TOOL_MAX_LOOKBACK_MINUTES`, `TOOL_MAX_RESULT_LINES`. 같은 도구·같은 인자 반복 요청은 실행하지 않고 오류 결과로 돌려준다
4. 도구 결과도 마스킹 후 전달한다
5. 루프가 최종 답을 못 내면(횟수 초과, 호출 오류) 1차 컨텍스트만으로 1회 분석으로 돌아가고, 메시지에 그 사실을 표시한다
6. 도구 호출 내역(도구 이름, 인자, 결과 줄 수, 소요 시간)을 로그에 남긴다

**완료 조건**
- 도구 루프 단위 테스트(모의 Bedrock 응답으로 toolUse → toolResult → 최종 답) 통과
- 반복 제한·중복 요청 차단·fallback이 테스트로 확인된다
- 실제 테스트 알람에서 도구 호출 기록이 로그에 남고, 메시지에 도구 호출 횟수가 표시된다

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
3. 도구 2개 추가: `query_cloudwatch_metrics`(GetMetricData), `query_cloudwatch_logs`(Logs Insights, 타임아웃 포함)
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
3. `/metrics` (Prometheus 형식): 수신 알람 수(경로별), 분석 성공·실패 수, Bedrock 호출 지연, 입력·출력 토큰 수, 도구 호출 수, Slack 전송 실패 수
4. `prometheus.yml.j2`에 `ai-analyzer:8000` 수집 job 추가 초안 (기존 loki job처럼 `*common_labels` 사용)
5. 에이전트용 알람 규칙 초안 (`files/rules/`): `AIAnalyzerDown`(TargetDown과 중복되지 않게 검토), Bedrock 오류율 급증, 토큰 사용량 급증
6. Grafana 대시보드 패널 초안 (에이전트 상태, 토큰 사용 추이)

**완료 조건**
- 에이전트 코드를 push하면 사람 개입 없이 모니터링 VM에 새 버전이 배포된다
- 배포 중 다른 모니터링 컨테이너는 재시작되지 않는다
- 일부러 헬스체크를 실패시키면 이전 버전으로 롤백된다
- Prometheus에서 에이전트 메트릭이 조회되고, 에이전트를 끄면 알람이 기존 채널로 온다

---

## 6. 아직 정하지 않은 것 (진행 중 결정)

- 기본 경로에 넣을 중요 알람 목록 (온프렘 알람 규칙 29개, CloudWatch Alarm 13개 중)
- 최종 사용 모델 (1차는 Amazon Nova 2 Lite로 진행. Claude Haiku 5.5는 계정에서 사용 가능해지면 나중에 시도해 비교)
- 4.1 설정값과 4단계 감지 기준값의 최종값
- 시스템 프롬프트 최종 문구
- 5단계 이미지 태그 파일 위치와 에이전트만 배포하는 Ansible 실행 방식