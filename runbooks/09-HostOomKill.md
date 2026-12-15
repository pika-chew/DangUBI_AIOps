# HostOomKill
> 마지막 확인: 2026-12-15 · 관련 평가 사례: 없음

## 이 알람의 뜻
- `increase(node_vmstat_oom_kill[5m]) > 0`이면 대기 시간 없이 발화한다. 최근 5분 안에 대상 호스트의 커널 OOM 종료 카운터가 증가했다는 뜻이다. 사건형 알람이므로 Slack에 `RESOLVED` 메시지를 보내지 않는다. (출처: 운영 Prometheus `/api/v1/rules?type=alert`, 2026-12-15 · `DangUBI_Infra/ansible/roles/monitoring/files/rules/node.yml` · Alertmanager `slack-event` 설정)

## 우리 환경에서 알아둘 사실
- `cluster="k8s"`에서는 컨테이너의 메모리 한도에 걸린 OOM 종료도 호스트 카운터에 포함될 수 있다. 대상 노드의 파드 상태와 당시 커널 로그를 대조한다. (출처: `DangUBI_Infra/ansible/roles/monitoring/files/rules/node.yml`의 `HostOomKill` 주석 · `prompts/environment.md`, 2026-12-15)
- OpenStack 호스트의 Alloy journal 설정은 `NetworkManager.service`와 `wpa_supplicant.service`를 수집한다. 커널 OOM 기록이 Loki에서 조회되지 않으면 대상 호스트의 journal에서 확인한다. (출처: `DangUBI_Infra/ansible/inventory/group_vars/openstack_nodes/vars.yml` 및 `ansible/roles/alloy/templates/config.alloy.j2`, 2026-12-15)

## 확인 순서
1. 알람 라벨의 `cluster`, `instance`를 `CLUSTER`, `INSTANCE`에 넣는다. 아래 식을 알람 시각 전후의 범위로 조회해 카운터가 늘어난 구간을 좁힌다. 같은 라벨의 `node_memory_MemAvailable_bytes`와 `node_memory_MemTotal_bytes`로 호스트의 메모리 여유도 확인한다. (출처: 운영 Prometheus의 `HostOomKill`, `NodeMemoryHigh` 규칙)

   ```promql
   increase(node_vmstat_oom_kill{cluster="CLUSTER",instance="INSTANCE"}[5m])
   ```

2. 해당 구간의 커널 로그에서 OOM 범위(호스트 전체 또는 메모리 cgroup), 종료된 프로세스와 시각을 확인한다. Kubernetes에서는 해당 노드에 있던 파드의 `Last State`, `Reason`, 종료 시각과 대조한다. OpenStack에서는 커널 로그에서 식별된 Docker 컨테이너의 OOM 상태와 메모리 한도를 확인한다. (출처: Infra의 `HostOomKill` 주석 · `prompts/environment.md`)

## 착각하기 쉬운 것
- 최근 30일 firing 이력이 없으며, 확인된 오판 기록도 없다. (출처: 운영 Prometheus `ALERTS`, 2026-12-15 · `runbooks/README.md`)

## 메트릭·로그로 알 수 없는 것 (missing에 적는다)
- 호스트 카운터만 있으면 OOM 범위나 종료된 프로세스를 특정할 수 없다. 당시 커널 로그, 컨테이너 종료 상태 또는 실제 메모리 사용량 기록 중 어떤 근거가 필요한지 적는다. 종료된 프로세스와 메모리 사용량이 늘어난 주체는 각각 확인한다. (출처: 운영 Prometheus의 `HostOomKill` 규칙 · `prompts/holmes_investigation.md`)

## 확인 명령 (읽기 전용)
- `FROM`·`TO`에는 알람 전후 시각을 넣는다. journal 명령은 대상 호스트에서 실행한다. `NS`·`POD` 또는 `CONTAINER`는 커널 로그와 당시 배치 정보를 확인해 정한다.

```sh
journalctl --since "$FROM" --until "$TO" --no-pager _TRANSPORT=kernel
kubectl -n "$NS" describe pod "$POD"
docker inspect --format '{{.State.OOMKilled}} {{.HostConfig.Memory}}' "$CONTAINER"
```
