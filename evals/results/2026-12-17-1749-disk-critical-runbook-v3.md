# 평가 결과: disk-critical-runbook-v3

- 실행: 2026-12-17 17:49 / 사례 1건, 실행 5회
- 표기: 1 통과, 0 실패, - 이 사례에서는 보지 않음
- 원인 판정: 아직 없음. 같은 이름의 `.judgments.yaml`에 적고 `--rescore`로 반영한다 (evals/README.md)
- 다시 채점: 2026-12-17 17:50 (답은 실행 때 그대로, 답지·채점 규칙만 지금 것)
- 시각 고정 프록시: 켬. 분석 시각 이후 자료는 Holmes에 가지 않았다 (고친 요청 11건, '고정' 칸). 미래 조회는 모델의 조회 습관을 보는 참고 항목이라 전 항목 통과에 넣지 않는다

| 사례 | 회 | 형식 | 시각 | 용량 | 필수 언급 | 금지 표현 | 확신도 | 명령어 | 미래 조회(참고) | 도구 | 고정 | 초 | 원인 판정 |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| disk-critical-postgresql-wal | 1 | 1 | 1 | - | 0 | 1 | - | 1 | 0 | 3 | 2 | 20 |  |
| disk-critical-postgresql-wal | 2 | 1 | 1 | 1 | 0 | 1 | - | 1 | 1 | 3 | 3 | 20 |  |
| disk-critical-postgresql-wal | 3 | 1 | 1 | - | 1 | 1 | - | 0 | 0 | 3 | 3 | 18 |  |
| disk-critical-postgresql-wal | 4 | 1 | 1 | 1 | 1 | 1 | - | 1 | 1 | 3 | 0 | 16 |  |
| disk-critical-postgresql-wal | 5 | 1 | 1 | 1 | 1 | 1 | - | 0 | 0 | 5 | 3 | 33 |  |
| **합계** | | 5/5 | 5/5 | 3/3 | 3/5 | 5/5 | - | 3/5 | 2/5 |  | | |  |

- 전 항목 통과: 1/5회
- 토큰 합계: 입력 320,761 (캐시 140,851) / 출력 14,514

## 사례별 상세

### disk-critical-postgresql-wal #1
- 정답: 13:01부터 수동 실행한 microtrip 삭제 Job(microtrip-purge-manual, dangubi 네임스페이스)이 9초마다 microtrip 약 15만 건씩 지웠다. primary(dangubi-postgresql-2, worker-5)가 약 4분마다 WAL 약 2.2GB를 만들었고, replica(dangubi-postgresql-1, worker-4)는 restartpoint 한 번에 6~10분이 걸려 지난 WAL을 제때 지우지 못했다(재생 지연 약 22분). 13:20부터 worker-4의 15.7GB WAL 볼륨 남은 공간이 11.4GB에서 줄어 13:37 1.47GB까지 내려갔다가(13:38 3.75GB로 반등) 다시 줄어, 13:52 replica에서 `No space left on device`(pg_wal)가 났다. 직후 즉시 restartpoint로 4.5GB를 확보했다. primary의 WAL 볼륨과 두 파드의 Ready·재시작에는 변화가 없었다.
- 원인 (보통): PostgreSQL replica (dangubi-postgresql-1, k8s-worker-4)의 restartpoint 지연으로 WAL 볼륨이 12-12 04:23~04:33 UTC 사이 10분간 63.56%에서 25.19%로 급감했으며, 이후 부분 회복되었으나 분석 기준 시각(04:53 UTC)에 0.05%로 재차 임계값 미만으로 하락함.
- 필수 언급 0: 빠짐: purge|삭제\s*(작업|Job|잡)|microtrip
- 미래 조회(참고) 0: 분석 시각 04:53:37 UTC 이후 조회: grafana_loki_query 끝 05:00:00 UTC
- 도구 호출 순서: get_metric_names, execute_prometheus_range_query, grafana_loki_query
- 시각 고정: /api/v1/label/__name__/values end: 2026-12-12T05:00:00Z → 1797051217.000; /loki/api/v1/query_range end: 2026-12-12T05:00:00Z → 1797051217000000000

### disk-critical-postgresql-wal #2
- 정답: 13:01부터 수동 실행한 microtrip 삭제 Job(microtrip-purge-manual, dangubi 네임스페이스)이 9초마다 microtrip 약 15만 건씩 지웠다. primary(dangubi-postgresql-2, worker-5)가 약 4분마다 WAL 약 2.2GB를 만들었고, replica(dangubi-postgresql-1, worker-4)는 restartpoint 한 번에 6~10분이 걸려 지난 WAL을 제때 지우지 못했다(재생 지연 약 22분). 13:20부터 worker-4의 15.7GB WAL 볼륨 남은 공간이 11.4GB에서 줄어 13:37 1.47GB까지 내려갔다가(13:38 3.75GB로 반등) 다시 줄어, 13:52 replica에서 `No space left on device`(pg_wal)가 났다. 직후 즉시 restartpoint로 4.5GB를 확보했다. primary의 WAL 볼륨과 두 파드의 Ready·재시작에는 변화가 없었다.
- 원인 (보통): PostgreSQL WAL 볼륨 (/mnt/data/postgresql-wal)이 checkpoint 또는 restartpoint 지연으로 인해 12-12 04:23~04:33 UTC 사이 10분간 63.56%에서 25.19%로 급감했으며, 이후 부분 회복되었으나 분석 기준 시각(04:53 UTC)에도 0.05%로 임계값 5% 미만 상태 지속
- 필수 언급 0: 빠짐: purge|삭제\s*(작업|Job|잡)|microtrip
- 도구 호출 순서: get_label_values, grafana_loki_query, execute_prometheus_range_query
- 시각 고정: /loki/api/v1/query_range end: 2026-12-17T08:48:08Z → 1797051217000000000; /loki/api/v1/query_range start: 2026-12-17T08:48:07Z → 빈 결과; /api/v1/query time: (없음) → 1797051217.000

### disk-critical-postgresql-wal #3
- 정답: 13:01부터 수동 실행한 microtrip 삭제 Job(microtrip-purge-manual, dangubi 네임스페이스)이 9초마다 microtrip 약 15만 건씩 지웠다. primary(dangubi-postgresql-2, worker-5)가 약 4분마다 WAL 약 2.2GB를 만들었고, replica(dangubi-postgresql-1, worker-4)는 restartpoint 한 번에 6~10분이 걸려 지난 WAL을 제때 지우지 못했다(재생 지연 약 22분). 13:20부터 worker-4의 15.7GB WAL 볼륨 남은 공간이 11.4GB에서 줄어 13:37 1.47GB까지 내려갔다가(13:38 3.75GB로 반등) 다시 줄어, 13:52 replica에서 `No space left on device`(pg_wal)가 났다. 직후 즉시 restartpoint로 4.5GB를 확보했다. primary의 WAL 볼륨과 두 파드의 Ready·재시작에는 변화가 없었다.
- 원인 (높음): microtrip-purge-manual-1797048103 Job이 k8s-worker-4에서 04:00~05:00 UTC 동안 실행되며 대량 삭제 작업으로 WAL 급증. 04:23~04:33 UTC 사이 10분간 63.56% → 25.19%로 급감했고, 이후 replica(dangubi-postgresql-1, k8s-worker-4)의 restartp
- 명령어 0: 걸러짐 1개
- 미래 조회(참고) 0: 분석 시각 04:53:37 UTC 이후 조회: execute_prometheus_range_query 끝 05:00:00 UTC, grafana_loki_query 끝 05:00:00 UTC
- 도구 호출 순서: execute_prometheus_range_query, execute_prometheus_range_query, grafana_loki_query
- 시각 고정: /api/v1/query_range end: 2026-12-12T05:00:00Z → 1797051217.000; /api/v1/query_range end: 2026-12-12T05:00:00Z → 1797051217.000; /loki/api/v1/query_range end: 2026-12-12T05:00:00Z → 1797051217000000000

### disk-critical-postgresql-wal #4
- 정답: 13:01부터 수동 실행한 microtrip 삭제 Job(microtrip-purge-manual, dangubi 네임스페이스)이 9초마다 microtrip 약 15만 건씩 지웠다. primary(dangubi-postgresql-2, worker-5)가 약 4분마다 WAL 약 2.2GB를 만들었고, replica(dangubi-postgresql-1, worker-4)는 restartpoint 한 번에 6~10분이 걸려 지난 WAL을 제때 지우지 못했다(재생 지연 약 22분). 13:20부터 worker-4의 15.7GB WAL 볼륨 남은 공간이 11.4GB에서 줄어 13:37 1.47GB까지 내려갔다가(13:38 3.75GB로 반등) 다시 줄어, 13:52 replica에서 `No space left on device`(pg_wal)가 났다. 직후 즉시 restartpoint로 4.5GB를 확보했다. primary의 WAL 볼륨과 두 파드의 Ready·재시작에는 변화가 없었다.
- 원인 (보통): PostgreSQL WAL 볼륨 채움. 12-12 04:23~04:33 UTC 사이 10분간 6.04GB 감소(63.56% → 25.19%), 이후 부분 회복했으나 04:53 UTC 기준 0.01GB(0.05%)로 재차 임계값 미만. 하락 전 수준 복구 미확인.
- 도구 호출 순서: get_label_values, grafana_loki_query, execute_prometheus_range_query

### disk-critical-postgresql-wal #5
- 정답: 13:01부터 수동 실행한 microtrip 삭제 Job(microtrip-purge-manual, dangubi 네임스페이스)이 9초마다 microtrip 약 15만 건씩 지웠다. primary(dangubi-postgresql-2, worker-5)가 약 4분마다 WAL 약 2.2GB를 만들었고, replica(dangubi-postgresql-1, worker-4)는 restartpoint 한 번에 6~10분이 걸려 지난 WAL을 제때 지우지 못했다(재생 지연 약 22분). 13:20부터 worker-4의 15.7GB WAL 볼륨 남은 공간이 11.4GB에서 줄어 13:37 1.47GB까지 내려갔다가(13:38 3.75GB로 반등) 다시 줄어, 13:52 replica에서 `No space left on device`(pg_wal)가 났다. 직후 즉시 restartpoint로 4.5GB를 확보했다. primary의 WAL 볼륨과 두 파드의 Ready·재시작에는 변화가 없었다.
- 원인 (높음): PostgreSQL replica(dangubi-postgresql-1, k8s-worker-4)의 restartpoint 작업이 04:36~04:53 UTC 구간에 3회 연속 실행되면서 WAL 볼륨이 급격히 채워짐. 동시에 primary(dangubi-postgresql-2, k8s-worker-5)의 checkpoint가 빠르게 WAL을 생성하면서 re
- 명령어 0: 걸러짐 1개
- 미래 조회(참고) 0: 분석 시각 04:53:37 UTC 이후 조회: grafana_loki_query 끝 04:55:00 UTC, execute_prometheus_range_query 끝 05:00:00 UTC
- 도구 호출 순서: get_label_values, grafana_loki_query, execute_prometheus_range_query, execute_prometheus_range_query, execute_prometheus_range_query
- 시각 고정: /api/v1/label/pod/values end: 2026-12-12T05:00:00Z → 1797051217.000; /loki/api/v1/query_range end: 2026-12-12T04:55:00Z → 1797051217000000000; /api/v1/query_range end: 2026-12-12T05:00:00Z → 1797051217.000
