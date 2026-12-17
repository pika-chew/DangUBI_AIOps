# NodeDiskCritical
> 마지막 확인: 2026-12-17 · 관련 평가 사례: disk-critical-postgresql-wal

## 이 알람의 뜻
- `node_filesystem_avail_bytes / node_filesystem_size_bytes × 100`은 파일시스템의 남은 공간 비율이다. 쓰기 가능한 대상에서 2분간 기준 미만이면 발화한다. NodeDiskAlmostFull보다 낮은 기준과 짧은 대기 시간을 쓴다. **질문에 있는 알람 규칙 식의 임계값을 사용한다.** (출처: `DangUBI_Infra`의 `ansible/roles/monitoring/files/rules/node.yml`, 2026-12-17)
- 이 알람이 뜨는 동안 같은 `cluster`, `instance`, `mountpoint`의 NodeDiskAlmostFull은 Alertmanager에서 억제된다. AlmostFull 분석이 없어도 이상하지 않다. (출처: `DangUBI_Infra`의 `ansible/roles/monitoring/templates/alertmanager.yml.j2` inhibit 규칙, 2026-12-17)

## 우리 환경에서 알아둘 사실
- 2026-12 기준 이 알람은 K8s 워커의 PostgreSQL WAL 마운트(`/mnt/data/postgresql-wal`, 15GB 고정 볼륨)에서 발화한 기록이 있다. WAL 마운트는 짧은 시간에 크게 줄었다가 checkpoint·restartpoint 뒤 한꺼번에 회복되는 모양을 보인다. 구성과 WAL 설정은 PostgreSQL 사실 카드를 따른다. (출처: 운영 Prometheus `ALERTS`, 2026-12-17 · `facts/DangUBI_GitOps/postgresql.md`)

## 확인 순서
1. 알람의 `cluster`, `instance`, `mountpoint`, `device`를 대입해 아래 PromQL을 지정된 조회 시작·종료 시각으로 범위 조회한다. 같은 라벨의 `node_filesystem_size_bytes`로 나눈 뒤 100을 곱해 남은 비율을 구한다. (출처: 운영 Prometheus 알람 규칙)

   ```promql
   node_filesystem_avail_bytes{cluster="CLUSTER",instance="INSTANCE",mountpoint="MOUNT",device="DEVICE"}
   ```

2. 하락 구간의 **직전과 직후 표본**을 비교해 바이트 변화량을 구한다. 짧은 시간에 여러 번 오르내렸다면 각 하락·회복을 따로 적는다. 백분율과 바이트는 같은 두 시점에서 비교한다. (출처: `runbooks/NodeDiskAlmostFull.md`)
3. **공간을 쓴 작업을 직접 조회한다.** 사전 조회의 그래프는 언제 얼마나 줄었는지만 알려 준다. 무엇이 썼는지는 따로 조회해야 하며, 이 조회를 `commands`로 미루지 않는다. (출처: `evals/results/2026-12-17-1739-disk-critical-runbook.md`)
   - K8s 노드면 하락 시작 시각 전후로 `kube_pod_info{node="INSTANCE"}`와 `kube_pod_info{namespace="dangubi"}`를 조회해 그때 돌던 Job 이름을 찾는다.
   - WAL 마운트면 WAL을 만드는 쪽이 다른 노드의 primary일 수 있다. 그래서 노드를 가리지 않고 `dangubi` 네임스페이스의 Job을 본다. 그다음 PostgreSQL 로그의 checkpoint·restartpoint 기록을 조회한다. (출처: `facts/DangUBI_GitOps/postgresql.md` · `evals/cases/disk-critical-postgresql-wal.yaml`)
   - 찾은 작업 이름과 시작 시각은 `cause`나 `evidence`에 적는다. 조회했는데도 찾지 못했으면 그 사실을 `missing`에 적는다.
4. 답변에 **알람 시각, 하락 구간과 변화량, 분석 시각까지 확인된 회복 여부**를 기록한다. 시각에는 시간대를 적는다. (출처: `prompts/holmes_investigation.md`)

## 착각하기 쉬운 것
- WAL 마운트 사례에서 카드 없이 조사하면 "WAL 아카이빙 지연"을 원인으로 추정했다. 이 환경은 WAL 아카이빙을 쓰지 않는다. CNPG의 `Failing restore_command on purpose` 로그도 정상 메시지라서 원인 근거가 아니다. (출처: `evals/results/2026-12-17-1714-pg-wal-nocard.md` · `facts/DangUBI_GitOps/postgresql.md`)
- WAL 마운트 알람은 인스턴스(노드)마다 따로 뜬다. 한 인스턴스의 알람을 데이터베이스 전체 장애로 단정하지 않는다. 다른 인스턴스의 같은 마운트와 파드 상태를 따로 확인한다. (출처: `facts/DangUBI_GitOps/postgresql.md`)

## 메트릭·로그로 알 수 없는 것 (missing에 적는다)
- 공간을 쓴 파일·디렉터리를 특정할 근거가 없으면 `missing`에 적는다. 운영자는 `du`로 현재 디렉터리별 사용량을 확인한다. (출처: `runbooks/NodeDiskAlmostFull.md`)

## 확인 명령 (읽기 전용)
- 알람 대상 호스트에서 `MOUNT`에 알람의 `mountpoint`를 넣는다. `du -x`는 해당 파일시스템 안에서만 집계한다.

```sh
df -hT -- "$MOUNT"
findmnt -T "$MOUNT"
du -x -h --max-depth=1 -- "$MOUNT"
```
