# KubeAPIErrorsHigh
> 마지막 확인: 2026-12-15 · 관련 평가 사례: 없음

## 이 알람의 뜻
- API 서버 인스턴스별로 최근 5분간의 HTTP 5xx 응답 비율이 5%를 초과한 상태가 10분 지속되면 발화한다. 분모는 같은 인스턴스의 전체 API 요청률이다. (출처: 운영 Prometheus `/api/v1/rules?type=alert`, 2026-12-15 · `DangUBI_Infra/ansible/roles/monitoring/files/rules/kubernetes.yml`)

## 우리 환경에서 알아둘 사실
- API 서버 메트릭은 `cluster="k8s"`, `job="apiserver"`, `instance="k8s-control-N"`으로 수집된다. 해당 노드의 파드는 `kube-system/kube-apiserver-k8s-control-N`이다(`N=1,2,3`). (출처: 운영 Prometheus `apiserver_request_total`, `kube_pod_info`, 2026-12-15)
- 컨트롤 플레인 구성 검증은 kubeconfig에 설정된 API 주소의 `/readyz`를 조회한다. 현재 준비 상태를 확인한 뒤, 알람이 지목한 인스턴스는 해당 파드의 상태와 로그로 조사한다. (출처: `DangUBI_Infra/ansible/roles/kubernetes/control_plane/tasks/main.yml`, 2026-12-15)

## 확인 순서
1. 알람이 시작되기 전부터 분석 시각까지 인스턴스별 전체 요청률과 5xx 요청률을 각각 조회한다. 두 값의 비율을 구해 5%를 넘긴 구간을 찾고, 같은 시각에 다른 API 서버도 영향을 받았는지 비교한다. 비율을 설명할 때 분모인 전체 요청률도 함께 기록한다. (출처: 운영 `KubeAPIErrorsHigh` 규칙)

   ```promql
   sum by (instance) (rate(apiserver_request_total{cluster="k8s",job="apiserver"}[5m]))
   ```

   ```promql
   sum by (instance) (rate(apiserver_request_total{cluster="k8s",job="apiserver",code=~"5.."}[5m]))
   ```

2. 대상 인스턴스의 5xx 요청률을 `sum by (code, verb, resource)`로 나눠 응답 코드와 요청 유형을 확인한다. 같은 시간대의 `{namespace="kube-system",pod="POD",container="kube-apiserver"}` 로그와 파드 상태를 대조한다. (출처: 운영 Prometheus `apiserver_request_total` · `prompts/holmes_investigation.md`)
3. API 서버 로그에 etcd 오류가 있으면 같은 시각 해당 컨트롤 플레인의 `etcd_server_has_leader`와 WAL 동기화 지연을 확인한다. (출처: 운영 `EtcdNoLeader`·`EtcdSlowDisk` 규칙 · `runbooks/10-EtcdSlowDisk.md`)

## 착각하기 쉬운 것
- 최근 30일 firing 이력이 없으며, 확인된 오판 기록도 없다. (출처: 운영 Prometheus `ALERTS`, 2026-12-15 · `runbooks/README.md`)

## 메트릭·로그로 알 수 없는 것 (missing에 적는다)
- 5xx 비율과 요청 유형만으로는 실패한 개별 요청이나 내부 오류의 원인을 특정할 수 없다. 당시 API 서버 로그 또는 감사 로그의 기록 중 필요한 항목을 `missing`에 적는다. (출처: 운영 `KubeAPIErrorsHigh` 규칙 · `prompts/holmes_investigation.md`)

## 확인 명령 (읽기 전용)
- `/readyz`는 현재 kubeconfig의 API 주소를 확인한다. `POD`에는 해당 인스턴스의 API 서버 파드, `FROM`에는 조사 시작 시각(RFC3339)을 넣는다.

```sh
kubectl get --raw='/readyz?verbose'
kubectl -n kube-system describe pod "$POD"
kubectl -n kube-system logs "$POD" -c kube-apiserver --since-time "$FROM" --timestamps
```
