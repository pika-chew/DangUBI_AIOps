# 평가 결과: daily-schedule-fix

- 실행: 2026-12-17 17:19 / 사례 1건, 실행 3회
- 표기: 1 통과, 0 실패, - 이 사례에서는 보지 않음
- 원인 판정: 아직 없음. 같은 이름의 `.judgments.yaml`에 적고 `--rescore`로 반영한다 (evals/README.md)
- 시각 고정 프록시: 켬. 분석 시각 이후 자료는 Holmes에 가지 않았다 (고친 요청 0건, '고정' 칸). 미래 조회는 모델의 조회 습관을 보는 참고 항목이라 전 항목 통과에 넣지 않는다

| 사례 | 회 | 형식 | 시각 | 용량 | 필수 언급 | 금지 표현 | 확신도 | 명령어 | 미래 조회(참고) | 도구 | 고정 | 초 | 원인 판정 |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| job-daily-pipeline-failed-steps | 1 | 1 | 1 | - | 1 | - | - | 1 | 1 | 0 | 0 | 9 |  |
| job-daily-pipeline-failed-steps | 2 | 1 | 1 | - | 1 | - | - | 1 | 1 | 0 | 0 | 10 |  |
| job-daily-pipeline-failed-steps | 3 | 1 | 1 | - | 1 | - | - | 1 | 1 | 0 | 0 | 9 |  |
| **합계** | | 3/3 | 3/3 | - | 3/3 | - | - | 3/3 | 3/3 |  | | |  |

- 전 항목 통과: 3/3회
- 토큰 합계: 입력 94,533 (캐시 45,396) / 출력 3,523

## 사례별 상세

### job-daily-pipeline-failed-steps #1
- 정답: 03:59 KST 무렵 daily-pipeline의 최종 배치 로그에서 reconcileStep과 dailyRequeueWaitStep의 실패를 보고했다. 뒤 단계들은 끝까지 실행됐고 최종 Job 결과는 FAILED였다. Kubernetes에서 BackoffLimitExceeded를 관측했다. 분석 시각까지 같은 CronJob의 다음 실행 결과는 관측되지 않았다.
- 원인 (높음): 배치 파이프라인의 reconcileStep 단계에서 오류 발생으로 Job 실패. BackoffLimitExceeded로 재시도 없이 종료됨.
- 도구 호출 순서: TodoWrite

### job-daily-pipeline-failed-steps #2
- 정답: 03:59 KST 무렵 daily-pipeline의 최종 배치 로그에서 reconcileStep과 dailyRequeueWaitStep의 실패를 보고했다. 뒤 단계들은 끝까지 실행됐고 최종 Job 결과는 FAILED였다. Kubernetes에서 BackoffLimitExceeded를 관측했다. 분석 시각까지 같은 CronJob의 다음 실행 결과는 관측되지 않았다.
- 원인 (높음): 배치 파이프라인의 reconcileStep 단계에서 오류 발생으로 Job 실패. BackoffLimitExceeded로 재시도 없이 종료됨.
- 도구 호출 순서: TodoWrite

### job-daily-pipeline-failed-steps #3
- 정답: 03:59 KST 무렵 daily-pipeline의 최종 배치 로그에서 reconcileStep과 dailyRequeueWaitStep의 실패를 보고했다. 뒤 단계들은 끝까지 실행됐고 최종 Job 결과는 FAILED였다. Kubernetes에서 BackoffLimitExceeded를 관측했다. 분석 시각까지 같은 CronJob의 다음 실행 결과는 관측되지 않았다.
- 원인 (높음): 배치 파이프라인의 reconcileStep 단계에서 오류 발생으로 Job 실패. BackoffLimitExceeded로 재시도 없이 종료됨.
- 도구 호출 순서: TodoWrite
