# NodeDiskAlmostFull
> 마지막 확인: 2026-12-15 · 관련 평가 사례: disk-os-cmp1-{0355,0755,1155,1555,1955}

## 이 알람의 뜻
- `node_filesystem_avail_bytes / node_filesystem_size_bytes × 100`은 파일시스템의 남은 공간 비율이다. 쓰기 가능한 대상에서 10분간 기준 미만이면 발화한다. 현행 기준은 OpenStack 컨트롤 노드 루트(`/`) 10%, 컴퓨트 노드 루트 7%, 그 외 대상 15%다. 과거 알람의 조건은 당시 `generatorURL`에서 확인한다. (출처: 운영 Prometheus `/api/v1/rules?type=alert`, 2026-12-15 · `runbooks/writing-prompt.md`)

## 우리 환경에서 알아둘 사실
- 2026-12-15 `os-cmp1`의 `/`는 `/dev/nvme0n1p2`(ext4), `/srv/node/swift1`은 `/dev/loop15`(XFS)로 관측됐다. Swift 마운트는 루트와 별도 시계열이고 15% 기준을 쓴다. (출처: 운영 Prometheus `node_filesystem_size_bytes`, `/api/v1/rules?type=alert`, 2026-12-15)
- 물리 노드 루트의 Cinder·Swift 이미지 사전 할당 내역은 이미 조사 프롬프트에 들어 있다. 루트의 평소 사용량을 해석할 때 그 기록을 참조한다. (출처: `prompts/environment.md` · `DangUBI_Infra`의 `origin/fix/openstack-root-disk-threshold:ansible/roles/monitoring/files/rules/node.yml`, 2026-12-15)

## 확인 순서
1. 알람의 `cluster`, `instance`, `mountpoint`, `device` 값을 대입한다. 알람 이전부터 분석 시각까지 아래 PromQL을 범위 조회하고, 같은 라벨의 `node_filesystem_size_bytes`로 나눈 뒤 100을 곱해 남은 비율을 구한다. 바이트 변화량을 함께 비교해 감소·회복의 시각과 크기를 확인한다. (출처: 운영 Prometheus 알람 규칙 · `origin/feature/eval-set:evals/cases/disk-os-cmp1-0355.yaml`)

   ```promql
   node_filesystem_avail_bytes{cluster="CLUSTER",instance="INSTANCE",mountpoint="MOUNT",device="DEVICE"}
   ```

2. 분석 시각까지의 그래프에서 알람 발화 시각, 실제 감소 시각, 회복 여부를 각각 확인한다. 원인을 좁힐 때는 감소·회복 구간에 해당 호스트의 로그를 조회한다. (출처: `prompts/holmes_investigation.md` · `origin/feature/eval-set:evals/cases/disk-os-cmp1-0755.yaml`)

## 착각하기 쉬운 것
- `os-cmp1` 평가에서 19:40 KST 전후 약 10분간 2.7GB 감소를 점진적 누적으로 해석했다. 03:55 분석에 이후 04:01의 회복을 반영했고, 당시 15% 규칙을 현행 7%로 읽었다. 용량 변화 시각과 당시 알람 식을 근거에 적는다. (출처: `origin/feature/eval-set:evals/results/2026-12-15-1005-baseline.judgments.yaml` · `runbooks/writing-prompt.md`)

## 메트릭·로그로 알 수 없는 것 (missing에 적는다)
- 공간을 쓰거나 비운 파일·디렉터리·프로세스를 특정할 근거가 없으면 빠진 자료를 `missing`에 적는다. 운영자는 `du`로 현재 디렉터리별 사용량을 확인한다. 과거의 파일 단위 변화를 확인하려면 당시 기록이 필요하다. (출처: `origin/feature/eval-set:evals/cases/disk-os-cmp1-0355.yaml` · `prompts/holmes_investigation.md`)

## 확인 명령 (읽기 전용)
- 알람 대상 호스트에서 `MOUNT`에 알람의 `mountpoint`를 넣는다. `du -x`는 해당 파일시스템 안에서만 집계한다.

```sh
df -hT -- "$MOUNT"
findmnt -T "$MOUNT"
du -x -h --max-depth=1 -- "$MOUNT"
```
