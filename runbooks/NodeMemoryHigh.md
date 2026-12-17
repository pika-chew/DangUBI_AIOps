# NodeMemoryHigh
> 마지막 확인: 2026-12-16 · 관련 평가 사례: memory-os-ctl1-threshold-recovery

## 이 알람의 뜻
- 사용 가능 메모리 비율(`node_memory_MemAvailable_bytes / node_memory_MemTotal_bytes × 100`)이 10% 미만인 상태가 10분 지속되면 발화한다. 값이 낮아질수록 여유가 줄어든다. `MemAvailable`에는 커널이 회수해 다시 쓸 수 있는 캐시가 일부 포함된다. (출처: 운영 Prometheus `/api/v1/rules?type=alert`, 2026-12-15 · `DangUBI_Infra/ansible/roles/monitoring/files/rules/node.yml`)

## 우리 환경에서 알아둘 사실
- 최근 30일 firing 시계열은 `cluster="openstack"`의 `os-ctl1`, `os-ctl2`에서 각각 1개였다. 두 노드는 OpenStack 컨트롤 노드이며, `os-ctl1~3`에는 MariaDB(Galera)와 RabbitMQ가 배치돼 있다. 이 노드의 Kolla 서비스는 Docker 컨테이너로 실행된다. (출처: 운영 Prometheus `ALERTS`, 2026-12-15 · `DangUBI_Infra/ansible/README.md` · `prompts/environment.md`)

## 확인 순서
1. 알람의 `cluster`·`instance`를 `CLUSTER`·`INSTANCE`에 대입한다. 아래 식을 알람 시작 전부터 분석 시각까지 조회해 10% 아래로 내려간 시각, 지속 시간, 회복 여부를 본다. OpenStack 컨트롤 노드가 대상이면 같은 구간의 다른 `os-ctl*` 노드와 비교한다. (출처: 운영 알람 규칙 · `prompts/holmes_investigation.md`)

   ```promql
   node_memory_MemAvailable_bytes{cluster="CLUSTER",instance="INSTANCE"}
     / node_memory_MemTotal_bytes{cluster="CLUSTER",instance="INSTANCE"} * 100
   ```

2. 같은 구간에 `increase(node_vmstat_oom_kill{cluster="CLUSTER",instance="INSTANCE"}[5m])`를 조회한다. 증가가 관측되면 당시 커널 로그에서 OOM 종료 기록과 프로세스 이름을 확인한다. (출처: `DangUBI_Infra/ansible/roles/monitoring/files/rules/node.yml`의 `HostOomKill`)
3. OpenStack 물리 노드는 해당 호스트에서 `free -h`의 `available`과 `docker stats --no-stream`의 컨테이너별 사용량을 확인한다. 이는 조회 시점의 값이다. 과거 알람은 그 시각에 수집된 호스트·컨테이너 자료와 대조한다. (출처: `prompts/environment.md` · `prompts/holmes_investigation.md`)

## 착각하기 쉬운 것
- 확인된 오판 기록 없음. (출처: `runbooks/README.md` 작성 목록 · `docs/implementation.md` 2-5 비교 결과, 2026-12-15)

## 메트릭·로그로 알 수 없는 것 (missing에 적는다)
- 호스트 전체 메모리 비율만으로는 어느 컨테이너나 프로세스가 사용량을 늘렸는지 특정할 수 없다. 알람 당시의 컨테이너별·프로세스별 메모리 자료 또는 OOM 종료 기록 중 필요한 항목을 `missing`에 적는다. (출처: 운영 알람 규칙 · `prompts/holmes_investigation.md`)

## 확인 명령 (읽기 전용)
- 알람의 대상 호스트에서 실행한다. `docker stats`는 OpenStack의 Kolla 컨테이너를 확인할 때 쓴다. `FROM`·`TO`는 조사 구간의 시작·끝 시각이다.

```sh
free -h
docker stats --no-stream
journalctl -k --since "$FROM" --until "$TO" --no-pager
```
