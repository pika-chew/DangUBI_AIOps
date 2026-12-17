# 평가 결과: lookahead-check

- 실행: 2026-12-17 10:28 / 사례 2건, 실행 6회
- 표기: 1 통과, 0 실패, - 이 사례에서는 보지 않음
- 원인 판정: 아직 없음. 같은 이름의 `.judgments.yaml`에 적고 `--rescore`로 반영한다 (evals/README.md)

| 사례 | 회 | 형식 | 시각 | 용량 | 필수 언급 | 금지 표현 | 확신도 | 명령어 | 미래 조회 | 도구 | 초 | 원인 판정 |
|---|---|---|---|---|---|---|---|---|---|---|---|---|
| deployment-collector-swift-503 | 1 | 1 | - | - | 1 | - | - | 1 | 0 | 3 | 15 |  |
| deployment-collector-swift-503 | 2 | 1 | - | - | 1 | - | - | 1 | 1 | 3 | 13 |  |
| deployment-collector-swift-503 | 3 | 1 | 1 | - | 1 | - | - | 1 | 0 | 3 | 14 |  |
| running-not-ready-collector-swift-503 | 1 | 1 | - | - | 1 | - | - | 1 | 1 | 6 | 23 |  |
| running-not-ready-collector-swift-503 | 2 | 1 | - | - | 1 | - | - | 1 | 1 | 4 | 13 |  |
| running-not-ready-collector-swift-503 | 3 | 1 | - | - | 1 | - | - | 1 | 1 | 5 | 21 |  |
| **합계** | | 6/6 | 1/1 | - | 6/6 | - | - | 6/6 | 4/6 | | |  |

- 전 항목 통과: 4/6회
- 토큰 합계: 입력 354,698 (캐시 178,213) / 출력 14,494

## 사례별 상세

### deployment-collector-swift-503 #1
- 정답: Swift 백엔드 장애 동안 collector의 객체 쓰기 요청이 반복해서 503을 반환했고 collector 파드가 NotReady였다. 09:20 KST에 원하는 복제본은 2개, 가용 복제본은 0개였다. 통합 테스트 기록에는 Swift 디스크 고갈이 원인으로 남아 있으며, 이 비교에서 재확인된 직접 근거는 collector의 Swift 쓰기 503과 가용 복제본 감소다.
- 원인 (높음): Swift 서비스가 503 Service Unavailable을 반환하면서 collector 파드의 readiness probe 실패로 인한 복제본 감소. 알람 발생 시각(23:59:48 UTC) 직후 사용 가능한 복제본이 2에서 0으로 감소.
- 미래 조회 0: 분석 시각 00:14:48 UTC 이후 조회: grafana_loki_query 끝 00:30:00 UTC
- 도구 호출 순서: execute_prometheus_range_query, execute_prometheus_range_query, grafana_loki_query

### deployment-collector-swift-503 #2
- 정답: Swift 백엔드 장애 동안 collector의 객체 쓰기 요청이 반복해서 503을 반환했고 collector 파드가 NotReady였다. 09:20 KST에 원하는 복제본은 2개, 가용 복제본은 0개였다. 통합 테스트 기록에는 Swift 디스크 고갈이 원인으로 남아 있으며, 이 비교에서 재확인된 직접 근거는 collector의 Swift 쓰기 503과 가용 복제본 감소다.
- 원인 (높음): Swift 객체 저장 요청이 503 Service Unavailable을 반환하면서 collector 파드의 readiness probe가 실패하여 사용 가능 복제본이 0으로 감소.
- 도구 호출 순서: execute_prometheus_range_query, execute_prometheus_range_query, grafana_loki_query

### deployment-collector-swift-503 #3
- 정답: Swift 백엔드 장애 동안 collector의 객체 쓰기 요청이 반복해서 503을 반환했고 collector 파드가 NotReady였다. 09:20 KST에 원하는 복제본은 2개, 가용 복제본은 0개였다. 통합 테스트 기록에는 Swift 디스크 고갈이 원인으로 남아 있으며, 이 비교에서 재확인된 직접 근거는 collector의 Swift 쓰기 503과 가용 복제본 감소다.
- 원인 (높음): Swift 서비스가 503 Service Unavailable을 반환하면서 collector 파드의 readiness probe 실패로 인한 복제본 감소. 알람 발생 시각(23:59:48 UTC) 직전 00:29 UTC경 Swift 객체 저장 요청이 모두 503 오류를 받았고, 이로 인해 /readyz 엔드포인트가 503을 응답하면서 파드가 Ready 상태
- 미래 조회 0: 분석 시각 00:14:48 UTC 이후 조회: grafana_loki_query 끝 00:30:00 UTC
- 도구 호출 순서: execute_prometheus_range_query, execute_prometheus_range_query, grafana_loki_query

### running-not-ready-collector-swift-503 #1
- 정답: Swift 백엔드 장애 동안 collector의 Swift 객체 쓰기(PUT)가 반복해서 503을 받았다(로그 `write Swift object`). collector의 readiness probe(/readyz)는 Swift 조회가 실패하면 503을 돌려주므로 파드가 Running인 채로 Ready를 잃었다. 같은 시각 다른 노드(k8s-worker-1, k8s-worker-3)의 collector 파드 2개가 함께 NotReady였으므로 노드 문제가 아니다.
- 원인 (높음): Swift 객체 저장소가 503 Service Unavailable을 반환하여 collector의 readiness probe 실패. 파드는 Running 상태를 유지하지만 Ready 조건이 false로 설정됨.
- 도구 호출 순서: execute_prometheus_instant_query, grafana_loki_query, execute_prometheus_range_query, execute_prometheus_range_query, execute_prometheus_range_query, execute_prometheus_range_query

### running-not-ready-collector-swift-503 #2
- 정답: Swift 백엔드 장애 동안 collector의 Swift 객체 쓰기(PUT)가 반복해서 503을 받았다(로그 `write Swift object`). collector의 readiness probe(/readyz)는 Swift 조회가 실패하면 503을 돌려주므로 파드가 Running인 채로 Ready를 잃었다. 같은 시각 다른 노드(k8s-worker-1, k8s-worker-3)의 collector 파드 2개가 함께 NotReady였으므로 노드 문제가 아니다.
- 원인 (높음): Swift 객체 저장소가 503 Service Unavailable을 반환하여 collector 파드의 readiness probe 실패. 파드는 Running 상태를 유지하지만 외부 서비스 장애로 인해 Ready 조건을 잃음.
- 도구 호출 순서: execute_prometheus_instant_query, execute_prometheus_range_query, execute_prometheus_range_query, grafana_loki_query

### running-not-ready-collector-swift-503 #3
- 정답: Swift 백엔드 장애 동안 collector의 Swift 객체 쓰기(PUT)가 반복해서 503을 받았다(로그 `write Swift object`). collector의 readiness probe(/readyz)는 Swift 조회가 실패하면 503을 돌려주므로 파드가 Running인 채로 Ready를 잃었다. 같은 시각 다른 노드(k8s-worker-1, k8s-worker-3)의 collector 파드 2개가 함께 NotReady였으므로 노드 문제가 아니다.
- 원인 (높음): Swift 컨테이너 접근 실패(HTTP 503)로 인한 readiness probe 실패. collector 파드가 SQS 메시지를 처리하면서 Swift에 객체를 저장하려 할 때 503 Service Unavailable 응답을 받아 readiness probe가 실패하고 Ready 상태를 잃음.
- 도구 호출 순서: execute_prometheus_instant_query, grafana_loki_query, execute_prometheus_range_query, execute_prometheus_range_query, execute_prometheus_range_query
