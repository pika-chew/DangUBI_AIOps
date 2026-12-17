# KubeDeploymentReplicasMismatch
> 마지막 확인: 2026-12-15 · 관련 평가 사례: 없음

## 이 알람의 뜻
- Deployment의 원하는 복제본 수(`kube_deployment_spec_replicas`)와 사용 가능한 복제본 수(`kube_deployment_status_replicas_available`)의 불일치가 15분간 지속되면 발화한다. 알람의 대상은 `namespace`와 `deployment`로 찾는다. (출처: 운영 Prometheus `/api/v1/rules?type=alert`, 2026-12-15 · `DangUBI_Infra/ansible/roles/monitoring/files/rules/kubernetes.yml`)

## 우리 환경에서 알아둘 사실
- `dangubi/collector`의 readiness probe는 `/readyz`를 호출한다. 최근 SQS 수신과 Swift 컨테이너 조회가 모두 성공하면 200, 실패하면 503을 반환한다. liveness probe는 HTTP 서버 응답을 확인하는 `/livez`를 호출한다. (출처: `DangUBI_GitOps/manifests/workloads/collector/deployment.yaml`, `DangUBI_Collector/health.go`, 2026-12-15)
- collector가 Swift 객체 저장 요청 실패를 기록할 때는 `write Swift object`로 표시한다. 파드 이벤트의 `/readyz` 503과 Swift 객체 저장 요청의 503을 각각의 요청 경로에서 확인한다. (출처: `DangUBI_Collector/health.go`, `DangUBI_Collector/swift.go`, 2026-12-15)

## 확인 순서
1. 알람의 `namespace`·`deployment`를 `NS`·`DEPLOYMENT`에 대입한다. `kube_deployment_spec_replicas{namespace="NS",deployment="DEPLOYMENT"}`와 `kube_deployment_status_replicas_available{namespace="NS",deployment="DEPLOYMENT"}`를 알람 전후에 각각 조회해 어느 값이 언제 바뀌었는지 본다. (출처: 운영 알람 규칙)
2. Deployment Events와 ReplicaSet을 확인해 조사할 파드를 찾는다. 파드의 Ready 조건과 Events를 보고, `{namespace="NS",pod="POD",container="CONTAINER"}` 로그를 같은 시각에 조회한다. (출처: `prompts/holmes_investigation.md` · `docs/implementation.md` 2-5 #2)
3. 대상이 `dangubi/collector`이면 readiness가 실패한 시각을 앱의 SQS 수신 오류 및 Swift 컨테이너 조회·객체 저장 오류와 대조한다. Swift 요청 실패가 확인되면 같은 시간대의 Swift 서비스 기록과 해당 파일시스템의 `node_filesystem_avail_bytes`를 확인한다. (출처: `DangUBI_Collector/health.go` · `docs/implementation.md` 2-5 #2)

## 착각하기 쉬운 것
- 통합 테스트 2-5 #2에서 Holmes와 기본 분석은 Swift 저장 요청의 503까지 확인했다. 503을 일으킨 Swift 디스크 고갈은 두 분석 모두 찾지 못했다. (출처: `docs/implementation.md` 2-5 #2 비교 결과)

## 메트릭·로그로 알 수 없는 것 (missing에 적는다)
- Swift 백엔드 장애의 직접 원인을 확인할 자료가 없으면, 당시 Swift 서비스 로그나 백엔드 파일시스템 용량 중 필요한 자료를 적는다. (출처: `docs/implementation.md` 2-5 #2 · `prompts/holmes_investigation.md`)

## 확인 명령 (읽기 전용)
- `NS`와 `DEPLOYMENT`는 알람 라벨에서, `POD`와 `CONTAINER`는 대상 ReplicaSet의 파드에서 확인한다.

```sh
kubectl -n "$NS" describe deployment "$DEPLOYMENT"
kubectl -n "$NS" describe pod "$POD"
kubectl -n "$NS" logs "$POD" -c "$CONTAINER" --timestamps
```
