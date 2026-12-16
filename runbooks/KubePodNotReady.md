# KubePodNotReady
> 마지막 확인: 2026-12-15 · 관련 평가 사례: pending-pg1

## 이 알람의 뜻
- 파드가 `Pending` 또는 `Unknown`인 시계열(`kube_pod_status_phase{phase=~"Pending|Unknown"} == 1`)이 15분간 지속되면 발화한다. 과거 알람은 당시 `generatorURL`의 식을 기준으로 읽는다. (출처: 운영 Prometheus `/api/v1/rules?type=alert`, 2026-12-15 · `docs/writing-prompt.md`)

## 우리 환경에서 알아둘 사실
- `dangubi-data/dangubi-postgresql`의 각 인스턴스는 같은 워커에 Cinder 정적 데이터 PV와 로컬 WAL PV가 필요하다. GitOps에 선언된 PV 쌍의 `nodeAffinity`는 각각 `k8s-worker-3`, `k8s-worker-4`, `k8s-worker-5`다. 대상 파드의 실제 배치 제약은 PVC가 가리키는 PV에서 확인한다. (출처: `DangUBI_GitOps/manifests/data/postgresql/postgresql-cluster.yaml`, `DangUBI_GitOps/manifests/infra/storage/postgresql-cinder-pvs.yaml`, `DangUBI_GitOps/manifests/infra/storage/postgresql-wal-local-pvs.yaml`, 2026-12-15)
- `local-postgresql-wal`은 `WaitForFirstConsumer`로 파드 배치 조건을 고려할 때까지 PVC 바인딩을 미룬다. WAL PVC의 `Pending`을 보면 파드의 스케줄링 이벤트와 함께 읽는다. (출처: `DangUBI_GitOps/manifests/infra/storage/storageclasses.yaml`, `DangUBI_GitOps/docs/storage.md`, 2026-12-15)
- GitOps에서 `postgresql-wal-local-worker-3`, `-4`, `-5`는 각각 `k8s-worker-3`, `-4`, `-5`에만 배치되도록 선언되어 있다. 같은 이름의 PV에 바인딩된 표본을 찾으면 선언된 제약과 당시 노드의 배치 차단을 대조한다. 당시 Kubernetes API의 `nodeAffinity` 원문은 별도로 확인한다. (출처: `DangUBI_GitOps/manifests/infra/storage/postgresql-wal-local-pvs.yaml`, 2026-12-15)

## 확인 순서
1. 알람의 `namespace`·`pod`를 `NS`·`POD`에 대입한다. `kube_pod_status_phase{namespace="NS",pod="POD"} == 1`과 `kube_pod_info{namespace="NS",pod="POD"}`를 지정된 시간 범위로 조회한다. 같은 이름의 파드가 교체됐다면 알람의 `uid`와 이전 UID를 구분하고, Pending 전후에 `node`가 찍힌 파드의 배치 노드를 확인한다. (출처: 운영 알람 규칙 · `prompts/holmes_investigation.md`)
2. **노드 자체 상태와 새 파드 배치 차단을 따로 확인한다.** 대상 노드의 `kube_node_status_condition{node="NODE",condition="Ready",status="true"}`와 `kube_node_spec_unschedulable{node="NODE"}`를 동일 시간대에 조회한다. `Ready=1`과 `unschedulable=1`은 동시에 관측될 수 있다. 배치 차단 전환과 Pending 시작의 시각을 비교한다. (출처: `prompts/holmes_investigation.md` · `origin/feature/eval-set:evals/cases/pending-pg1.yaml`)
3. **다른 노드에 배치할 수 있었는지 확인한다.** `dangubi-postgresql` 파드면 WAL PVC가 바인딩된 PV와 그 `spec.nodeAffinity`를 확인한다. 노드의 배치 차단과 볼륨의 노드 제약이 모두 확인되면 두 사실을 원인 설명에 연결한다. PVC·PV 또는 당시 스케줄러 Events를 조회할 수 없으면 필요한 자료를 `missing`에 적는다. 종료 로그는 `{namespace="NS",pod="POD"}`로 비교한다. (출처: Infra의 `KubePodNotReady` 규칙 · 위 GitOps PostgreSQL PV 매니페스트 · `origin/feature/eval-set:evals/cases/pending-pg1.yaml`)

## 착각하기 쉬운 것
- `pending-pg1`에서는 PostgreSQL 정상 종료 중 나온 `context canceled`와 Alloy memberlist의 `Suspect` 로그를 근거로 API 연결 또는 네트워크 장애로 오판했다. 이 사례에서 노드는 Ready를 유지했고, 배치 차단과 로컬 WAL PV 제약으로 복제본이 Pending에 머물렀다. (출처: `docs/writing-prompt.md` · `origin/feature/eval-set:evals/results/2026-12-15-1005-baseline.judgments.yaml`)

## 메트릭·로그로 알 수 없는 것 (missing에 적는다)
- 당시 스케줄러 Events나 PVC·PV 바인딩 정보가 없으면 어떤 자료가 빠졌는지 `missing`에 적는다. 아래 명령으로 현재 상태를 확인하고, 과거 시점은 당시 기록을 찾는다. 배치를 차단한 사람과 이유가 필요하면 감사·변경 기록이 필요하다고 적는다. (출처: `prompts/holmes_investigation.md` · `origin/feature/eval-set:evals/cases/pending-pg1.yaml`)

## 확인 명령 (읽기 전용)
- `NS`, `POD`에는 알람의 라벨을, `PVC`, `PV`에는 각각 파드와 PVC에서 확인한 이름을 넣는다.

```sh
kubectl -n "$NS" describe pod "$POD"
kubectl -n "$NS" describe pvc "$PVC"
kubectl get pv "$PV" -o yaml
```
