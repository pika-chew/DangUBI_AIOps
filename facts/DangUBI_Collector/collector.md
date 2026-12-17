---
match:
  - {namespace: dangubi, pod: "collector-*"}
  - {namespace: dangubi, deployment: collector}
sources:
  - DangUBI_GitOps:manifests/workloads/collector/deployment.yaml
  - DangUBI_Collector:health.go
  - DangUBI_Collector:swift.go
checked: 2026-12-17
---
- `dangubi/collector`의 readiness probe는 `/readyz`를 호출한다. 최근 SQS 수신과 Swift 컨테이너 조회가 모두 성공하면 200, 하나라도 실패하면 503을 반환한다. (출처: `DangUBI_Collector/health.go`, `DangUBI_GitOps/manifests/workloads/collector/deployment.yaml`)
- liveness probe는 HTTP 서버 응답만 확인하는 `/livez`를 호출한다. 외부 서비스(SQS·Swift) 장애로는 재시작되지 않게 나눠 두었으므로, 외부 장애 동안 파드는 `Running`이면서 Ready를 잃을 수 있다. (출처: 같은 두 파일)
- collector가 Swift 객체 저장에 실패하면 로그에 `write Swift object`로 남긴다. 파드 이벤트의 `/readyz` 503과 Swift 객체 저장 요청의 503은 요청 경로가 다르므로 각각 확인한다. (출처: `DangUBI_Collector/swift.go`, `DangUBI_Collector/health.go`)
