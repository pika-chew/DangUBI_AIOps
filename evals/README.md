# 평가 세트 (2-8)

과거에 실제로 울린 알람을 Holmes에 다시 조사시켜, 사람이 확인한 정답과 비교한다.
런북·프롬프트·코드·모델을 **바꾸기 전과 후**에 돌려 점수를 비교하는 데 쓴다. 매일 돌리는 것이 아니다.

실행 방법은 [레포 README의 "평가 세트 실행"](../README.md#평가-세트-실행-2-8)을 본다.

## 폴더

| 경로 | 내용 | 커밋 |
|---|---|---|
| `cases/*.yaml` | 사례 1건 = 파일 1개 | O |
| `case.py` | 사례 파일 형식 (틀리면 pytest가 실패한다) | O |
| `score.py` | 자동 채점 규칙 | O |
| `run.py` | Holmes 호출 → 채점 → 결과 표 | O |
| `results/*.md` | 실행 결과 표 | O |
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
| 시각 | 나온 `HH:MM`이 모두 실제 사건·알람 발생·조사 범위(발생 6시간 전 ~ 발생 후 30분)의 시작과 끝·분석 시각 ±10분 안. `12:18 UTC`처럼 UTC로 적힌 시각은 KST로 바꿔 보고, 표기가 없으면 KST로 본다 | 원인, 근거 |
| 용량 | 나온 GB·MB·TB가 모두 `amounts_gb` 범위 안 (초당 속도 `MB/s`는 제외) | 원인, 근거 |
| 필수 언급 | `must_mention`이 모두 나옴 | 원인, 근거, 부족한 자료 |
| 금지 표현 | `must_not_mention`이 하나도 없음 | 원인, 근거, 부족한 자료 |
| 확신도 | `confidence_max` 이하 | |
| 명령어 | 걸러진(상태를 바꾸는) 명령어 없음 | |

시각이나 용량이 답에 없으면 그 항목은 `-`(보지 않음)다. **원인이 맞는지는 자동으로 보지 않는다.** 결과 표의 원인 문장을 정답과 비교해 사람이 적는다.

## 사례를 추가하는 법

운영에서 틀린 리포트를 찾았을 때 한다.

1. Grafana에서 실제로 무슨 일이 있었는지 확인한다 (값이 바뀐 시각, 전후 값, 용량)
2. 라벨은 `ALERTS{alertname="..."}`에서, startsAt은 Slack 리포트에서, 규칙 식은 그때의 규칙에서 가져온다
3. 리포트가 실제로 틀린 표현을 `must_not_mention`에, 맞으면 꼭 나와야 할 말을 `must_mention`에 넣는다
4. `pytest tests/test_eval_score.py`로 파일 형식을 확인한다
   - 기존 사례의 답지를 고쳤으면 `python -m evals.run --rescore evals/results/raw/<파일>.json`으로 저장된 답을 다시 채점한다 (Holmes 호출 없음). 원문은 각자 PC에만 있으므로, 실행한 사람이 한다
5. 새 사례는 처음에 `holdout`으로 넣는다. 고치는 작업에 쓰기 시작하면 `tune`으로 바꾼다
