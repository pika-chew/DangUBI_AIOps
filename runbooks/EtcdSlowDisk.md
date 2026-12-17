# EtcdSlowDisk
> 마지막 확인: 2026-12-15 · 관련 평가 사례: 없음

## 이 알람의 뜻
- etcd가 WAL(쓰기 선행 로그)을 디스크에 동기화하는 데 걸린 시간의 p99(99백분위)가 인스턴스별 5분 구간에서 0.5초를 초과한 상태로 10분 지속되면 발화한다. (출처: 운영 Prometheus `/api/v1/rules?type=alert`, 2026-12-15 · `DangUBI_Infra/ansible/roles/monitoring/files/rules/kubernetes.yml`)

## 우리 환경에서 알아둘 사실
- kubeadm의 stacked etcd 구성으로 `kube-system`의 `etcd-k8s-control-N` 파드는 `k8s-control-N` 노드에서 실행된다(`N=1,2,3`). 메트릭 라벨은 `cluster="k8s"`, `job="etcd"`, `instance="k8s-control-N"`이다. (출처: 운영 Prometheus `kube_pod_info`, `etcd_disk_wal_fsync_duration_seconds_count` · `DangUBI_Infra/ansible/roles/kubernetes/control_plane/tasks/main.yml`, 2026-12-15)
- Terraform에 선언된 VM 배치는 `k8s-control-1` → `az-os-ctl3`, `k8s-control-2` → `az-os-ctl2`, `k8s-control-3` → `az-os-ctl1`이다. 물리 호스트를 조사할 때는 당시 실제 VM 위치를 확인한다. (출처: `DangUBI_Infra/terraform_openstack/modules/compute/k8s_control_plane.tf`, 2026-12-15)

## 확인 순서
1. 알람 시각 전후로 아래 PromQL을 범위 조회한다. 알람의 `instance`와 나머지 etcd 멤버를 비교해 지연이 한 멤버에 집중됐는지 살핀다. (출처: 운영 `EtcdSlowDisk` 규칙)

   ```promql
   histogram_quantile(0.99,
     sum by (instance, le) (rate(etcd_disk_wal_fsync_duration_seconds_bucket{cluster="k8s",job="etcd"}[5m]))
   )
   ```

2. 같은 구간의 `etcd_server_has_leader{cluster="k8s",job="etcd"}`를 비교하고, 대상 etcd 파드의 로그에서 WAL 동기화나 리더 변화 기록을 확인한다. (출처: Infra의 `EtcdNoLeader`·`EtcdSlowDisk` 규칙 · 운영 Prometheus `etcd_server_has_leader`, 2026-12-15)
3. 대상 파드의 인자와 hostPath 마운트를 확인해 WAL이 저장된 노드의 경로를 찾는다. `--wal-dir`이 설정돼 있으면 그 경로를, 기본 구성이면 `--data-dir`의 `member/wal`을 확인한다. 노드에서 해당 경로의 마운트 장치를 찾아 지연 시각의 장치 쓰기 지표와 대조한다. (출처: kubeadm stacked etcd 배치 · 운영 `EtcdSlowDisk` 규칙)

## 착각하기 쉬운 것
- 최근 30일 firing 이력이 없으며, 확인된 오판 기록도 없다. (출처: 운영 Prometheus `ALERTS`, 2026-12-15 · `runbooks/README.md`)

## 메트릭·로그로 알 수 없는 것 (missing에 적는다)
- WAL p99만으로는 지연이 발생한 물리 장치나 I/O를 늘린 작업을 특정할 수 없다. WAL의 마운트 장치, 당시 VM 배치, 장치별 쓰기 지표 중 필요한 자료를 `missing`에 적는다. (출처: 운영 `EtcdSlowDisk` 규칙 · `prompts/holmes_investigation.md`)

## 확인 명령 (읽기 전용)
- `POD`는 해당 etcd 파드 이름, `FROM`은 조사 시작 시각(RFC3339)이다. `WAL_DIR`는 호스트에 매핑된 WAL 경로이며, `findmnt`는 대상 컨트롤 플레인 노드에서 실행한다.

```sh
kubectl -n kube-system describe pod "$POD"
kubectl -n kube-system logs "$POD" -c etcd --since-time "$FROM" --timestamps
findmnt --target "$WAL_DIR" -o TARGET,SOURCE,FSTYPE
```
