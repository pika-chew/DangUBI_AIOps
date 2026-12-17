# 평가 세트 (2-8)

과거에 실제로 울린 알람을 Holmes에 다시 조사시켜, 사람이 확인한 정답과 비교한다.
런북·프롬프트·코드·모델을 **바꾸기 전과 후**에 돌려 점수를 비교하는 데 쓴다. 매일 돌리는 것이 아니다.

실행 방법은 [레포 README의 "평가 세트 실행"](../README.md#평가-세트-실행-2-8)을 본다. 비교 평가는 운영과 같은 조건(`--prometheus-url`, `--loki-url`로 사전 수집 켬)에 `--clamp`를 붙여 돌린다.

다른 체크아웃의 운영 코드로 돌려야 하면(예: main과 브랜치 비교) `PYTHONPATH`로 그 체크아웃을 앞에 둔다.

```bash
PYTHONPATH="../DangUBI_AIOps-main:." python -P -m evals.run --label main --repeat 3
```

`--rescore`는 Holmes를 부르지 않으므로 터널·compose 없이 실행할 수 있다.

## 폴더

| 경로 | 내용 | 커밋 |
|---|---|---|
| `cases/*.yaml` | 사례 1건 = 파일 1개 | O |
| `case.py` | 사례 파일 형식 (틀리면 pytest가 실패한다) | O |
| `score.py` | 자동 채점 규칙 | O |
| `run.py` | Holmes 호출 → 채점 → 결과 표 | O |
| `clamp_proxy.py` | 시각 고정 프록시 (`--clamp`) | O |
| `results/*.md` | 실행 결과 표 | O |
| `results/*.judgments.yaml` | 원인 판정 (1/0과 이유) | O |
| `judgment.py` | 판정 파일 형식 | O |
| `results/raw/` | Holmes 답 원문 | X |

## 사례 파일 형식

```yaml
id: pending-pg1                 # 파일 이름과 같아야 한다
title: 한 줄 설명
split: tune                     # tune: 고칠 때 보는 사례 / holdout: 확인에만 쓰는 사례
source: >-                      # 어디서 왔고 언제 검증했는지, 언제까지 다시 돌릴 수 있는지
  운영 Slack 리포트 2026-12-11 18:57 KST. 2026-12-14 Grafana로 검증.
analyzed_at: "2026-12-11T09:57:00Z"   # 원래 리포트가 나온 시각 (UTC)
alerts:
  - labels: {alertname: KubePodNotReady, namespace: dangubi-data, pod: dangubi-postgresql-1, ...}
    annotations: {summary: "..."}
    startsAt: "2026-12-11T09:42:00Z"
    expr: kube_pod_status_phase{phase=~"Pending|Unknown"} == 1   # 당시 규칙 식
truth:
  summary: 사람이 읽는 정답 (원인 판정 기준)
  events:                       # 실제로 일어난 일. KST HH:MM
    - {at: "18:40", desc: "worker-4 cordon"}
checks:
  must_mention: ["cordon|unschedulable|스케줄"]   # 정규식. 줄마다 하나씩 모두 나와야 한다
  must_not_mention: ["네트워크\\s*분할"]          # 정규식. 하나라도 나오면 실패
  confidence_max: 보통                             # 이보다 높으면 실패 (정답을 알 수 없는 사례)
  amounts_gb: [[2.3, 3.1, "19:40 감소"]]           # 답에 나온 용량은 이 범위 중 하나여야 한다
  extra_times: []                                  # events 말고도 써도 되는 시각
  time_tolerance_min: 10
```

## 자동 채점 항목

| 항목 | 통과 조건 | 어디서 보나 |
|---|---|---|
| 형식 | 운영과 같은 검사(`parse_analysis`) 통과 | 답 전체 |
| 시각 | 사건 시각은 실제 사건·알람 발생·분석 시각 등 답지에 있는 값의 ±10분 안인지 본다. 별도 근거에 `조회 범위(UTC): 06:00~07:00`으로 쓴 범위는 실제 재현 조회 범위 내인지 확인한다. 시간대가 없으면 KST로 본다. | 원인, 근거 |
| 용량 | 나온 GB·MB·TB가 모두 `amounts_gb` 범위 안 (초당 속도 `MB/s`는 제외) | 원인, 근거 |
| 필수 언급 | `must_mention`이 모두 나옴 | 원인, 근거, 부족한 자료 |
| 금지 표현 | `must_not_mention`이 하나도 없음 | 원인, 근거, 부족한 자료 |
| 확신도 | `confidence_max` 이하 | |
| 명령어 | 걸러진(상태를 바꾸는) 명령어 없음 | |
| 미래 조회 | 범위·로그 조회의 끝이 분석 시각(`analyzed_at`) + 1분 이내. 끝이 없거나 상대 시각(`-3600`)이면 "지금" 기준이라 실패. 즉시 조회는 늘 "지금"을 보므로 성공해서 자료를 받았으면 실패 (실패한 즉시 조회는 받은 자료가 없어 통과) | Holmes 도구 호출 인자 (`tool_queries`). 인자를 저장하기 전의 원문은 `-` |

`--clamp`로 돌린 결과는 표 머리가 "미래 조회(참고)"가 되고 "전 항목 통과"에 넣지 않는다 (아래 "시각 고정 프록시").

시각이나 용량이 답에 없으면 그 항목은 `-`(보지 않음)다. 응답이 없거나 형식이 깨진 경우 형식은 실패로 표시하고 나머지 항목은 `-`로 둔다. **원인이 맞는지는 자동으로 보지 않는다.** 아래 "원인 판정"으로 따로 적는다.

## 시각 고정 프록시

재현 평가는 과거 알람을 다시 조사시킨다. Holmes가 조회 끝을 "지금"으로 두거나 즉시 조회(항상 현재 시각)를 쓰면, 당시에는 없던 자료(회복 등)를 근거로 써서 점수가 좋아진다. 지시문으로 막아도 반복되어(2026-12-17 3회 평가에서 36회 중 4회) 조회 요청 자체를 고친다.

`--clamp`를 주면 `run.py`가 Holmes 설정이 보는 `localhost:9090`(Prometheus)·`localhost:3100`(Loki)에 프록시를 띄우고, 사례마다 분석 시각(`analyzed_at`)을 알려 준다. 같은 포트의 SSH 터널은 끄고, 원본은 `--prometheus-url`·`--loki-url`로 준다.

| 요청 | 처리 |
|---|---|
| 조회 끝(`end`)·즉시 조회 시각(`time`)이 분석 시각 이후이거나 없음 | 분석 시각으로 바꾼다 |
| 조회 시작까지 분석 시각 이후 | 원본을 부르지 않고 빈 결과 |
| Loki 상대 범위(`since`) | 분석 시각 기준 절대 시작으로 바꾼다 |
| `/api/v1/alerts` (지금 울리는 알람) | 빈 목록 |
| `/api/v1/rules` | 규칙 식은 두고 현재 상태(울리는 알람, 마지막 평가)를 지운다 |
| `/loki/api/v1/tail` (실시간 로그) | 막는다 |

- GET 쿼리 문자열과 POST 폼 둘 다 고친다. 시각은 초, 밀리·나노초 정수, RFC3339를 읽는다
- 고친 요청은 결과 표의 "고정" 칸(건수)과 사례별 상세의 "시각 고정" 줄에 남는다
- 미래 조회 칸은 모델이 미래를 조회하려 한 습관을 보여주는 참고 항목이 된다. 운영은 알람 직후에 분석하므로 이 습관이 문제가 되지 않는다
- 프록시를 켜지 않은 실행은 지금처럼 미래 조회도 "전 항목 통과"에 들어간다. 원문(raw)의 `clamps` 키로 구분하므로 `--rescore`도 같은 규칙을 따른다

## 원인 판정

결과 표의 마지막 칸이다. 원인 문장을 사례의 정답(`truth.summary`)과 비교해 1(맞음)/0(틀림)과 이유를 적는다.
결과 표(md)는 `--rescore` 때 새로 쓰이므로 표에 직접 적지 않고, 같은 이름의 판정 파일에 적는다.

```yaml
# evals/results/2026-12-15-1005-baseline.judgments.yaml
judged_by: 이름 (날짜)
items:
  - {case: pending-pg1, attempt: 1, cause: 0, note: "API 연결 끊김으로 판단. cordon·local PV 언급 없음"}
```

```bash
python -m evals.run --rescore evals/results/raw/2026-12-15-1005-baseline.json   # 판정을 표에 반영
```

판정 기준 (사례마다 같은 기준으로, 자동 채점 결과는 보지 않고 원인 문장만 본다):
- 정답의 **무엇이 일어났나**(방향, 대략의 크기, 한 번에인지 서서히인지)와 맞으면 1
- 정답이 "알 수 없음"인 부분을 구체적 원인으로 **단정**하면 0. "가능성", "원인 미상"은 괜찮다
- 분석 시각에 아직 일어나지 않은 일(예: 회복)을 사실로 쓰면 0
- 결과 표 머리에 판정한 사람이 나온다. Claude가 판정했으면 사람이 훑어보고 `judged_by`에 검토자를 덧붙인다

## 사례를 추가하는 법

운영에서 틀린 리포트를 찾았을 때 한다.

1. Grafana에서 실제로 무슨 일이 있었는지 확인한다 (값이 바뀐 시각, 전후 값, 용량)
2. 라벨은 `ALERTS{alertname="..."}`에서, startsAt은 Slack 리포트에서, 규칙 식은 그때의 규칙에서 가져온다
3. 리포트가 실제로 틀린 표현을 `must_not_mention`에, 맞으면 꼭 나와야 할 말을 `must_mention`에 넣는다
4. `pytest tests/test_eval_score.py`로 파일 형식을 확인한다
   - 기존 사례의 답지를 고쳤으면 `python -m evals.run --rescore evals/results/raw/<파일>.json`으로 저장된 답을 다시 채점한다 (Holmes 호출 없음). 원문은 각자 PC에만 있으므로, 실행한 사람이 한다
5. 새 사례는 처음에 `holdout`으로 넣는다. 고치는 작업에 쓰기 시작하면 `tune`으로 바꾼다
