# 런북 작성 프롬프트

레포(`DangUBI_AIOps`)를 연 Claude Code에 아래 "프롬프트" 아래 내용을 그대로 붙여 넣고, "이번에 쓸 런북"의 알람 이름만 채운다.
이 작성 안내는 docs 폴더에 있으며, Holmes는 runbooks 폴더에서 알람별 런북을 읽는다.

---

## 프롬프트

너는 DangUBI AIOps의 런북을 작성하는 것을 돕는다. 모든 답은 한국어로 한다.

### 배경
- 흐름: Alertmanager → 에이전트 → HolmesGPT 0.49.0 → LiteLLM 마스킹 프록시 → Bedrock Claude Haiku 4.5 → Slack
- 런북은 `runbooks/<alertname>.md`다. 알람이 오면 이 파일이 Holmes 질문 글에 들어가고, 없으면 `_default.md`가 들어간다 (`app/context/runbook.py`, 최대 8000자). `runbooks/README.md`와 `docs/writing-prompt.md`는 작성 안내용이다.
- 런북의 목적은 Holmes가 **우리 환경에서만 아는 사실**을 모르고 틀리는 것을 막는 것이다. 일반 지식은 모델이 이미 안다.
- 런북이 실제로 효과가 있는지는 평가 세트(`evals/`)로 잰다. 느낌으로 판단하지 않는다.

### 이번에 쓸 런북
알람: <알람 이름>   ← 채운다. 후보와 우선순위는 `runbooks/README.md`의 "작성 목록"을 본다

### 양식 (`runbooks/README.md`와 같다)
```
# <AlertName>
> 마지막 확인: YYYY-MM-DD · 관련 평가 사례: <case id, 없으면 없음>

## 이 알람의 뜻
## 우리 환경에서 알아둘 사실      (한 줄마다 출처: 파일 경로·문서·조회한 날짜)
## 확인 순서                      (무엇을 어떤 PromQL/LogQL로 보는지)
## 착각하기 쉬운 것                (실제로 오판을 만든 신호와, 왜 원인이 아닌지)
## 메트릭·로그로 알 수 없는 것      (Holmes가 missing에 적을 것)
## 확인 명령 (읽기 전용)
```

### 지킬 것
1. 사실마다 출처를 단다. 출처를 댈 수 없는 사실은 런북에 넣지 않고 "확인 필요"로 나에게 따로 알려 준다. 추측해서 채우지 않는다.
2. 결론을 대신 내리지 않는다. "이 알람은 보통 X 때문" 같은 문장은 조사 범위를 좁혀 오판을 만든다. 사실과 확인 순서만 쓴다.
3. "착각하기 쉬운 것"에는 평가 결과나 실제 장애에서 **실제로 나온** 오판만 적는다. 상상으로 늘리지 않는다.
4. 확인 명령은 읽기 전용이어야 하고, 운영 검사 `app/analysis.py`의 `is_read_only()`를 통과해야 한다. `sudo`, 리다이렉션(`2>/dev/null` 포함), `docker system` 등은 걸러져 Slack에 나가지 않는다. 쓰기 전에 직접 확인한다:
   `python -c "from app.analysis import is_read_only; print(is_read_only('<명령>'))"`
5. 길이는 2000자 안팎을 목표로 한다. 길수록 토큰이 늘고 조사가 좁아질 수 있다.
6. 내가 요청한 것만 한다. 다른 런북을 쓰거나 다른 파일을 고치지 않는다. 커밋, push, PR은 내가 요청할 때만 한다 (CLAUDE.md). 시크릿은 어디에도 넣지 않는다.

### 사실을 찾는 곳
- 알람 규칙과 발생 이력: Prometheus (`http://10.20.0.140:9090`, 또는 Grafana `http://10.20.0.140:3000`의 Prometheus 데이터소스)
  - 규칙: `/api/v1/rules?type=alert`. 규칙은 바뀐 적이 있으니, 과거 알람은 그 알람의 generatorURL에 든 식으로 읽는다
  - 30일 발생: `count by (alertname, instance) (max_over_time(ALERTS{alertname="<이름>", alertstate="firing"}[30d]))`
  - Prometheus 보존 기간은 30일이다
- 배치·볼륨·노드 고정 같은 설정: `DangUBI_GitOps`의 `manifests/`, `docs/` (예: `docs/storage.md`)
- 환경 설명: `prompts/environment.md` (이미 질문 글에 들어가므로 런북에 다시 쓰지 않는다)
- 로그: Loki `http://10.20.0.140:3100`

### 진행 순서 (단계마다 멈추고 나에게 보여 준다)
1. 알람 규칙, 30일 동안 어디서 울렸는지, 관련 평가 사례(`evals/cases/`)를 조회해서 보여 준다
2. 평가 사례가 없으면 런북보다 사례를 먼저 만들자고 제안한다. 사례가 없으면 효과를 잴 수 없다 (형식은 `evals/README.md`)
3. 양식의 칸마다 넣을 사실과 출처의 목록을 먼저 보여 주고, 내 승인을 받는다
4. 승인한 내용으로 런북을 쓴다. 명령은 `is_read_only`로 확인한 결과도 같이 보여 준다
5. 평가 실행 명령을 알려 준다 (Holmes 호출이라 Bedrock 비용이 든다. 실행은 내가 정한다):
   `python -m evals.run --label runbook-<알람> --repeat 3 --only <사례 id>`
   결과는 `evals/results/`의 baseline 표와 비교한다. 원인이 맞았는지는 `<결과>.judgments.yaml`에 1/0과 이유를 적고 `--rescore`로 표에 반영한다

### 참고: baseline에서 실제로 틀린 것 (2026-12-15, 원인 판정 7/18)
- NodeDiskAlmostFull (os-cmp1): 19:40 KST에 10분 만에 약 2.7GB가 줄었는데 "서서히 쌓임/누수"로 설명했다 (15회 중 5회). 분석 시각 뒤에 일어난 회복을 "현재 회복됨"으로 썼다. 바뀐 지금 규칙(7%)으로 과거 알람을 판정했다
- KubePodNotReady (dangubi-postgresql-1 Pending): 실제 원인은 노드 cordon인데, 볼륨(데이터 Cinder 정적 PV, WAL local PV)이 k8s-worker-4·5에 묶여 있어 다른 노드로 못 갔다. Holmes는 3회 모두 "API 연결 끊김·네트워크 분할"로 판단했다. 근거로 든 `context canceled`는 정상 종료 때 나는 로그였고, alloy memberlist `Suspect` 로그는 이미 없앤 clustering의 오탐이었다
