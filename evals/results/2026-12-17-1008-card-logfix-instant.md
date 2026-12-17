# 평가 결과: card-logfix-instant

- 실행: 2026-12-17 10:08 / 사례 2건, 실행 6회
- 표기: 1 통과, 0 실패, - 이 사례에서는 보지 않음
- 원인 판정: 아직 없음. 같은 이름의 `.judgments.yaml`에 적고 `--rescore`로 반영한다 (evals/README.md)

| 사례 | 회 | 형식 | 시각 | 용량 | 필수 언급 | 금지 표현 | 확신도 | 명령어 | 도구 | 초 | 원인 판정 |
|---|---|---|---|---|---|---|---|---|---|---|---|
| deployment-collector-swift-503 | 1 | 1 | - | - | 1 | - | - | 1 | 3 | 15 |  |
| deployment-collector-swift-503 | 2 | 1 | - | - | 1 | - | - | 1 | 4 | 16 |  |
| deployment-collector-swift-503 | 3 | 1 | 1 | - | 1 | - | - | 1 | 3 | 14 |  |
| running-not-ready-collector-swift-503 | 1 | 1 | - | - | 1 | - | - | 1 | 4 | 14 |  |
| running-not-ready-collector-swift-503 | 2 | 1 | - | - | 1 | - | - | 1 | 4 | 15 |  |
| running-not-ready-collector-swift-503 | 3 | 1 | - | - | 1 | - | - | 1 | 4 | 14 |  |
| **합계** | | 6/6 | 1/1 | - | 6/6 | - | - | 6/6 | | |  |

- 전 항목 통과: 6/6회
- 토큰 합계: 입력 314,358 (캐시 115,416) / 출력 13,192

## 사례별 상세

### deployment-collector-swift-503 #1
- 정답: Swift 백엔드 장애 동안 collector의 객체 쓰기 요청이 반복해서 503을 반환했고 collector 파드가 NotReady였다. 09:20 KST에 원하는 복제본은 2개, 가용 복제본은 0개였다. 통합 테스트 기록에는 Swift 디스크 고갈이 원인으로 남아 있으며, 이 비교에서 재확인된 직접 근거는 collector의 Swift 쓰기 503과 가용 복제본 감소다.
- 원인 (보통): collector 파드의 readiness probe 실패로 인한 복제본 감소. Swift 객체 저장 요청이 503 오류를 반환하면서 /readyz 엔드포인트가 503을 응답했을 가능성이 높음.
- 도구 호출 순서: execute_prometheus_range_query, execute_prometheus_range_query, grafana_loki_query

### deployment-collector-swift-503 #2
- 정답: Swift 백엔드 장애 동안 collector의 객체 쓰기 요청이 반복해서 503을 반환했고 collector 파드가 NotReady였다. 09:20 KST에 원하는 복제본은 2개, 가용 복제본은 0개였다. 통합 테스트 기록에는 Swift 디스크 고갈이 원인으로 남아 있으며, 이 비교에서 재확인된 직접 근거는 collector의 Swift 쓰기 503과 가용 복제본 감소다.
- 원인 (높음): Swift 서비스가 503 Service Unavailable을 반환하면서 collector 파드의 readiness probe 실패로 인한 복제본 감소. 23:59:48 UTC 경 사용 가능한 복제본이 2에서 0으로 감소했으며, 이후 지속적으로 0 상태 유지.
- 도구 호출 순서: execute_prometheus_range_query, execute_prometheus_range_query, grafana_loki_query, grafana_loki_query

### deployment-collector-swift-503 #3
- 정답: Swift 백엔드 장애 동안 collector의 객체 쓰기 요청이 반복해서 503을 반환했고 collector 파드가 NotReady였다. 09:20 KST에 원하는 복제본은 2개, 가용 복제본은 0개였다. 통합 테스트 기록에는 Swift 디스크 고갈이 원인으로 남아 있으며, 이 비교에서 재확인된 직접 근거는 collector의 Swift 쓰기 503과 가용 복제본 감소다.
- 원인 (높음): collector 파드의 readiness probe 실패로 인한 복제본 감소. 23:59:48 UTC 경 사용 가능한 복제본이 2에서 0으로 급감했으며, 이는 두 파드 모두 Ready 상태를 잃었음을 의미함.
- 도구 호출 순서: execute_prometheus_range_query, execute_prometheus_range_query, grafana_loki_query

### running-not-ready-collector-swift-503 #1
- 정답: Swift 백엔드 장애 동안 collector의 Swift 객체 쓰기(PUT)가 반복해서 503을 받았다(로그 `write Swift object`). collector의 readiness probe(/readyz)는 Swift 조회가 실패하면 503을 돌려주므로 파드가 Running인 채로 Ready를 잃었다. 같은 시각 다른 노드(k8s-worker-1, k8s-worker-3)의 collector 파드 2개가 함께 NotReady였으므로 노드 문제가 아니다.
- 원인 (보통): collector 파드의 readiness probe가 외부 서비스(SQS 또는 Swift) 장애로 인해 503을 반환하여 Ready 상태를 잃음. 파드는 Running 상태를 유지하지만 probe 실패로 Ready 조건이 false 상태로 전환됨.
- 도구 호출 순서: execute_prometheus_instant_query, execute_prometheus_range_query, execute_prometheus_range_query, grafana_loki_query

### running-not-ready-collector-swift-503 #2
- 정답: Swift 백엔드 장애 동안 collector의 Swift 객체 쓰기(PUT)가 반복해서 503을 받았다(로그 `write Swift object`). collector의 readiness probe(/readyz)는 Swift 조회가 실패하면 503을 돌려주므로 파드가 Running인 채로 Ready를 잃었다. 같은 시각 다른 노드(k8s-worker-1, k8s-worker-3)의 collector 파드 2개가 함께 NotReady였으므로 노드 문제가 아니다.
- 원인 (높음): Swift 서비스가 503 Service Unavailable을 반환하여 collector의 readiness probe(/readyz)가 실패. 파드는 Running 상태이지만 Ready 조건이 false로 설정됨.
- 도구 호출 순서: execute_prometheus_instant_query, execute_prometheus_range_query, execute_prometheus_range_query, grafana_loki_query

### running-not-ready-collector-swift-503 #3
- 정답: Swift 백엔드 장애 동안 collector의 Swift 객체 쓰기(PUT)가 반복해서 503을 받았다(로그 `write Swift object`). collector의 readiness probe(/readyz)는 Swift 조회가 실패하면 503을 돌려주므로 파드가 Running인 채로 Ready를 잃었다. 같은 시각 다른 노드(k8s-worker-1, k8s-worker-3)의 collector 파드 2개가 함께 NotReady였으므로 노드 문제가 아니다.
- 원인 (높음): Swift 서비스가 503 Service Unavailable을 반환하여 collector 파드의 readiness probe 실패. 파드는 Running 상태이지만 외부 서비스 장애로 Ready 조건을 잃음.
- 도구 호출 순서: execute_prometheus_range_query, execute_prometheus_range_query, execute_prometheus_range_query, grafana_loki_query
