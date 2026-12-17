# KubePodRunningNotReady
> 마지막 확인: 2026-12-15 · 관련 평가 사례: 없음

## 이 알람의 뜻
- `kube_pod_status_phase{phase="Running"} == 1`인 파드에서 `kube_pod_status_ready{condition="true"} == 0`이 15분간 지속되면 발화한다. 이 식으로 Ready 조건이 참이 아님을 확인하고, 상세 이유는 파드와 노드에서 조사한다. (출처: 운영 Prometheus `/api/v1/rules?type=alert`, 2026-12-15 · `DangUBI_Infra/ansible/roles/monitoring/files/rules/kubernetes.yml`)

## 우리 환경에서 알아둘 사실
- `calico-system/calico-node`, `metallb-system/metallb-speaker`, `monitoring/alloy`는 DaemonSet이다. 같은 노드에서 여러 네임스페이스의 파드가 함께 Ready를 잃었는지 비교할 때 이 파드들의 상태도 확인한다. (출처: 운영 Prometheus `kube_daemonset_status_desired_number_scheduled`, 2026-12-15)

## 확인 순서
1. 알람의 `cluster`, `namespace`, `pod` 값을 `CLUSTER`, `NS`, `POD`에 대입한다. 알람 시작 전부터 분석 시각까지 `kube_pod_status_ready`와 `kube_pod_status_phase`를 조회해 Ready가 꺼진 시각을 찾고, `kube_pod_info{cluster="CLUSTER",namespace="NS",pod="POD"}`로 당시 배치 노드와 파드 UID를 확인한다. (출처: 운영 알람 규칙 · `prompts/holmes_investigation.md`)
2. 당시 노드를 `NODE`에 대입한다. `kube_node_status_condition{cluster="CLUSTER",node="NODE",condition="Ready"} == 1`을 조회해 `status`가 `true`, `false`, `unknown` 중 무엇이었는지 본다. 그래프에 값이 없으면 수집 누락 여부를 확인한다. 아래 쿼리로 같은 노드에서 Ready를 잃은 파드의 시점을 비교한다. (출처: `prompts/holmes_investigation.md` · `docs/implementation.md` 2-5 #5)

   ```promql
   kube_pod_info{cluster="CLUSTER",node="NODE"}
     and on (cluster, namespace, pod, uid)
   (kube_pod_status_ready{cluster="CLUSTER",condition="true"} == 0)
   ```

3. 파드 이벤트와 `{namespace="NS",pod="POD"}` 로그에서 같은 시각의 오류를 찾아 노드 상태가 바뀐 시각과 대조한다. 노드의 Ready 변경 이유는 노드 이벤트와 kubelet 기록에서 확인한다. (출처: 운영 알람 규칙 · `docs/implementation.md` 2-5 #5)

## 착각하기 쉬운 것
- 통합 테스트 2-5 #5에서 기본 분석은 파드의 연결 끊김을 네트워크·IP 할당 문제로 설명했다. 당시에는 노드의 `Ready=Unknown` 전환과 같은 노드 파드들의 동시 실패가 확인됐다. (출처: `docs/implementation.md` 2-5 #5 비교 결과)

## 메트릭·로그로 알 수 없는 것 (missing에 적는다)
- `Ready=Unknown`으로 바뀐 이유를 확인할 자료가 부족하면 당시 노드 이벤트와 kubelet 로그 중 필요한 항목을 `missing`에 적는다. (출처: `prompts/holmes_investigation.md` · `docs/implementation.md` 2-5 #5)

## 확인 명령 (읽기 전용)
- `NS`, `POD`는 알람 라벨에서, `NODE`는 조사한 파드의 배치 정보에서 확인한다.

```sh
kubectl -n "$NS" describe pod "$POD"
kubectl describe node "$NODE"
kubectl get events -A --field-selector "involvedObject.kind=Node,involvedObject.name=$NODE"
```
