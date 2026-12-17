# NodeDiskAlmostFull
> 마지막 확인: 2026-12-15 · 관련 평가 사례: disk-os-cmp1-{0355,0755,1155,1555,1955}

## 이 알람의 뜻
- `node_filesystem_avail_bytes / node_filesystem_size_bytes × 100`은 파일시스템의 남은 공간 비율이다. 쓰기 가능한 대상에서 10분간 기준 미만이면 발화한다. **질문에 있는 알람 규칙 식의 임계값을 사용한다.** 식이 빠져 현재 규칙만 조회할 수 있으면 과거 알람의 임계값은 `missing`에 적는다. (출처: 운영 Prometheus `/api/v1/rules?type=alert`, 2026-12-15 · `docs/writing-prompt.md`)

## 우리 환경에서 알아둘 사실
- 2026-12-15 `os-cmp1`의 `/`는 `/dev/nvme0n1p2`(ext4), `/srv/node/swift1`은 `/dev/loop15`(XFS)로 관측됐다. 루트와 Swift 마운트는 각각 별도 파일시스템 시계열이다. (출처: 운영 Prometheus `node_filesystem_size_bytes`, 2026-12-15)
- 물리 노드 루트의 Cinder·Swift 이미지 사전 할당 내역은 이미 조사 프롬프트에 들어 있다. 루트의 평소 사용량을 해석할 때 그 기록을 참조한다. (출처: `prompts/environment.md` · `DangUBI_Infra`의 `origin/fix/openstack-root-disk-threshold:ansible/roles/monitoring/files/rules/node.yml`, 2026-12-15)

## 확인 순서
1. 알람의 `cluster`, `instance`, `mountpoint`, `device`를 대입해 아래 PromQL을 지정된 조회 시작·종료 시각으로 범위 조회한다. 같은 라벨의 `node_filesystem_size_bytes`로 나눈 뒤 100을 곱해 남은 비율을 구한다. (출처: 운영 Prometheus 알람 규칙)

   ```promql
   node_filesystem_avail_bytes{cluster="CLUSTER",instance="INSTANCE",mountpoint="MOUNT",device="DEVICE"}
   ```

2. 전체 그래프에서 가장 뚜렷한 하락 구간을 찾아 **하락 직전과 직후의 표본**을 비교한다. 표본 간격이 넓으면 해당 구간을 좁혀 다시 조회한다. `직전 바이트 − 직후 바이트`가 양수면 그만큼 공간이 사용된 것이다. 백분율과 바이트는 같은 두 시점에서 비교한다. (출처: 운영 Prometheus 알람 규칙 · `origin/feature/eval-set:evals/cases/disk-os-cmp1-0355.yaml`)
3. 답변에 **알람 시각, 하락 구간과 변화량, 분석 시각까지 확인된 회복 여부**를 각각 기록한다. 회복이 보이면 같은 방식으로 증가 구간을 확인한다. 변화 시각은 시간대를 명시하고, 하락·회복 구간에 해당 호스트의 로그를 조회한다. (출처: `prompts/holmes_investigation.md` · `origin/feature/eval-set:evals/cases/disk-os-cmp1-0755.yaml`)

## 착각하기 쉬운 것
- `os-cmp1` 평가에서 짧은 하락을 점진적 누적으로 해석했고, 분석 기준 시각 이후의 회복을 당시 상태에 반영했다. 과거 알람에 현재 임계값을 적용한 오판도 있었다. (출처: `origin/feature/eval-set:evals/results/2026-12-15-1005-baseline.judgments.yaml`)

## 메트릭·로그로 알 수 없는 것 (missing에 적는다)
- 공간을 쓰거나 비운 파일·디렉터리·프로세스를 특정할 근거가 없으면 빠진 자료를 `missing`에 적는다. 운영자는 `du`로 현재 디렉터리별 사용량을 확인한다. 과거의 파일 단위 변화를 확인하려면 당시 기록이 필요하다. (출처: `origin/feature/eval-set:evals/cases/disk-os-cmp1-0355.yaml` · `prompts/holmes_investigation.md`)

## 확인 명령 (읽기 전용)
- 알람 대상 호스트에서 `MOUNT`에 알람의 `mountpoint`를 넣는다. `du -x`는 해당 파일시스템 안에서만 집계한다.

```sh
df -hT -- "$MOUNT"
findmnt -T "$MOUNT"
du -x -h --max-depth=1 -- "$MOUNT"
```
