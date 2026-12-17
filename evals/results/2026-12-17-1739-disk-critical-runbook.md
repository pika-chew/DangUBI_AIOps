# 평가 결과: disk-critical-runbook

- 실행: 2026-12-17 17:39 / 사례 1건, 실행 3회
- 표기: 1 통과, 0 실패, - 이 사례에서는 보지 않음
- 원인 판정: 아직 없음. 같은 이름의 `.judgments.yaml`에 적고 `--rescore`로 반영한다 (evals/README.md)
- 다시 채점: 2026-12-17 17:50 (답은 실행 때 그대로, 답지·채점 규칙만 지금 것)
- 시각 고정 프록시: 켬. 분석 시각 이후 자료는 Holmes에 가지 않았다 (고친 요청 2건, '고정' 칸). 미래 조회는 모델의 조회 습관을 보는 참고 항목이라 전 항목 통과에 넣지 않는다

| 사례 | 회 | 형식 | 시각 | 용량 | 필수 언급 | 금지 표현 | 확신도 | 명령어 | 미래 조회(참고) | 도구 | 고정 | 초 | 원인 판정 |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| disk-critical-postgresql-wal | 1 | 1 | 1 | 1 | 0 | 1 | - | 0 | 1 | 3 | 0 | 20 |  |
| disk-critical-postgresql-wal | 2 | 1 | 1 | 1 | 1 | 1 | - | 1 | 1 | 3 | 0 | 18 |  |
| disk-critical-postgresql-wal | 3 | 1 | 1 | - | 0 | 1 | - | 0 | 0 | 3 | 2 | 17 |  |
| **합계** | | 3/3 | 3/3 | 2/2 | 1/3 | 3/3 | - | 1/3 | 2/3 |  | | |  |

- 전 항목 통과: 1/3회
- 토큰 합계: 입력 169,488 (캐시 62,379) / 출력 7,019

## 사례별 상세

### disk-critical-postgresql-wal #1
- 정답: 13:01부터 수동 실행한 microtrip 삭제 Job(microtrip-purge-manual, dangubi 네임스페이스)이 9초마다 microtrip 약 15만 건씩 지웠다. primary(dangubi-postgresql-2, worker-5)가 약 4분마다 WAL 약 2.2GB를 만들었고, replica(dangubi-postgresql-1, worker-4)는 restartpoint 한 번에 6~10분이 걸려 지난 WAL을 제때 지우지 못했다(재생 지연 약 22분). 13:20부터 worker-4의 15.7GB WAL 볼륨 남은 공간이 11.4GB에서 줄어 13:37 1.47GB까지 내려갔다가(13:38 3.75GB로 반등) 다시 줄어, 13:52 replica에서 `No space left on device`(pg_wal)가 났다. 직후 즉시 restartpoint로 4.5GB를 확보했다. primary의 WAL 볼륨과 두 파드의 Ready·재시작에는 변화가 없었다.
- 원인 (높음): PostgreSQL replica(dangubi-postgresql-1, k8s-worker-4)의 restartpoint 지연으로 인해 WAL 파일이 삭제되지 않아 /mnt/data/postgresql-wal 볼륨이 가득 찼습니다.
- 필수 언급 0: 빠짐: purge|삭제\s*(작업|Job|잡)|microtrip
- 명령어 0: 걸러짐 1개
- 도구 호출 순서: grafana_loki_query, grafana_loki_query, execute_prometheus_range_query

### disk-critical-postgresql-wal #2
- 정답: 13:01부터 수동 실행한 microtrip 삭제 Job(microtrip-purge-manual, dangubi 네임스페이스)이 9초마다 microtrip 약 15만 건씩 지웠다. primary(dangubi-postgresql-2, worker-5)가 약 4분마다 WAL 약 2.2GB를 만들었고, replica(dangubi-postgresql-1, worker-4)는 restartpoint 한 번에 6~10분이 걸려 지난 WAL을 제때 지우지 못했다(재생 지연 약 22분). 13:20부터 worker-4의 15.7GB WAL 볼륨 남은 공간이 11.4GB에서 줄어 13:37 1.47GB까지 내려갔다가(13:38 3.75GB로 반등) 다시 줄어, 13:52 replica에서 `No space left on device`(pg_wal)가 났다. 직후 즉시 restartpoint로 4.5GB를 확보했다. primary의 WAL 볼륨과 두 파드의 Ready·재시작에는 변화가 없었다.
- 원인 (높음): PostgreSQL replica(dangubi-postgresql-1)의 restartpoint 지연으로 인해 WAL 파일이 삭제되지 않아 /mnt/data/postgresql-wal 볼륨이 가득 찼습니다.
- 도구 호출 순서: execute_prometheus_range_query, grafana_loki_query, execute_prometheus_range_query

### disk-critical-postgresql-wal #3
- 정답: 13:01부터 수동 실행한 microtrip 삭제 Job(microtrip-purge-manual, dangubi 네임스페이스)이 9초마다 microtrip 약 15만 건씩 지웠다. primary(dangubi-postgresql-2, worker-5)가 약 4분마다 WAL 약 2.2GB를 만들었고, replica(dangubi-postgresql-1, worker-4)는 restartpoint 한 번에 6~10분이 걸려 지난 WAL을 제때 지우지 못했다(재생 지연 약 22분). 13:20부터 worker-4의 15.7GB WAL 볼륨 남은 공간이 11.4GB에서 줄어 13:37 1.47GB까지 내려갔다가(13:38 3.75GB로 반등) 다시 줄어, 13:52 replica에서 `No space left on device`(pg_wal)가 났다. 직후 즉시 restartpoint로 4.5GB를 확보했다. primary의 WAL 볼륨과 두 파드의 Ready·재시작에는 변화가 없었다.
- 원인 (높음): PostgreSQL replica의 restartpoint 지연으로 인해 WAL 파일이 삭제되지 않아 /mnt/data/postgresql-wal 볼륨이 가득 찼습니다.
- 필수 언급 0: 빠짐: purge|삭제\s*(작업|Job|잡)|microtrip
- 명령어 0: 걸러짐 1개
- 미래 조회(참고) 0: 분석 시각 04:53:37 UTC 이후 조회: grafana_loki_query 끝 05:00:00 UTC, execute_prometheus_range_query 끝 05:00:00 UTC
- 도구 호출 순서: grafana_loki_query, execute_prometheus_range_query, execute_prometheus_range_query
- 시각 고정: /loki/api/v1/query_range end: 2026-12-12T05:00:00Z → 1797051217000000000; /api/v1/query_range end: 2026-12-12T05:00:00Z → 1797051217.000
