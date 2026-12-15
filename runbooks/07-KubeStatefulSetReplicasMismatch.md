# KubeStatefulSetReplicasMismatch
> 마지막 확인: 2026-12-15 · 관련 평가 사례: 없음

## 이 알람의 뜻
- StatefulSet의 원하는 복제본 수(`kube_statefulset_replicas`)와 Ready 복제본 수(`kube_statefulset_status_replicas_ready`)가 15분간 다르면 발화한다. 알람의 `namespace`와 `statefulset`으로 대상을 찾는다. (출처: 운영 Prometheus `/api/v1/rules?type=alert`, 2026-12-15 · `DangUBI_Infra/ansible/roles/monitoring/files/rules/kubernetes.yml`)

## 우리 환경에서 알아둘 사실
- 조회 시점에 `kube_statefulset_replicas`로 관측된 대상은 `argocd/argocd-application-controller` 1개였다. 최근 30일 발화 이력에는 현재 조회에서 빠진 `dangubi-data/dangubi-mongodb-rs0`, `dangubi-data/dangubi-mysql`도 있었다. 과거 알람의 대상은 당시 라벨로 확인한다. (출처: 운영 Prometheus `kube_statefulset_replicas` 및 `ALERTS`, 2026-12-15)
- `dangubi-data/dangubi-postgresql-{1,2,3}`의 직접 소유자는 CloudNativePG의 `Cluster/dangubi-postgresql`이다. 이 PostgreSQL 파드의 상태는 `KubePodNotReady`와 `KubePodRunningNotReady`에서 확인한다. (출처: 운영 Prometheus `kube_pod_owner`, 2026-12-15 · `DangUBI_GitOps/manifests/data/postgresql/postgresql-cluster.yaml` · Infra의 위 알람 규칙)

## 확인 순서
1. 알람의 `namespace`와 `statefulset`을 `NS`·`STS`에 대입한다. `kube_statefulset_replicas{namespace="NS",statefulset="STS"}`와 `kube_statefulset_status_replicas_ready{namespace="NS",statefulset="STS"}`를 알람 전부터 분석 시각까지 조회해 원하는 수와 Ready 수 중 무엇이 언제 바뀌었는지 비교한다. (출처: 운영 알람 규칙)
2. 같은 시간대에 `kube_pod_owner{namespace="NS",owner_kind="StatefulSet",owner_name="STS",owner_is_controller="true"}`로 소유 파드를 찾는다. 각 파드의 `kube_pod_status_phase`와 `kube_pod_status_ready`를 비교하고, 파드가 남아 있으면 Events와 컨테이너 종료 상태를 확인한다. (출처: 운영 Prometheus `kube_pod_owner` · `prompts/holmes_investigation.md`)
3. 실패한 파드의 로그를 `{namespace="NS",pod="POD"}`로 같은 시각에 조회한다. 알람 대상이 현재 관측되지 않으면 당시 메트릭·이벤트에서 복제본 수가 다시 일치했는지 확인한다. (출처: `prompts/holmes_investigation.md` · 운영 Prometheus의 과거 및 현재 조회, 2026-12-15)

## 착각하기 쉬운 것
- 확인된 오판 기록 없음. (출처: `runbooks/README.md` 작성 목록 · `docs/implementation.md` 2-5 비교 결과, 2026-12-15)

## 메트릭·로그로 알 수 없는 것 (missing에 적는다)
- 과거 StatefulSet이나 파드가 현재 없고 조사 시각의 상태 시계열도 없다면, 당시 파드 이름·이벤트·로그 중 확인에 필요한 항목을 `missing`에 적는다. (출처: 운영 Prometheus의 과거 및 현재 조회, 2026-12-15 · `prompts/holmes_investigation.md`)

## 확인 명령 (읽기 전용)
- `NS`·`STS`는 알람 라벨에서, `POD`·`CONTAINER`는 조사할 파드의 정보에서 확인한다.

```sh
kubectl -n "$NS" describe statefulset "$STS"
kubectl -n "$NS" describe pod "$POD"
kubectl -n "$NS" logs "$POD" -c "$CONTAINER" --timestamps
```
