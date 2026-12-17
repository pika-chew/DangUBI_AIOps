---
match:
  - {mountpoint: /mnt/data/postgresql-wal}
  - {alertname: "Postgres*"}
  - {namespace: dangubi-data, pod: "dangubi-postgresql-*"}
  - {namespace: dangubi-data, persistentvolumeclaim: "dangubi-postgresql-*"}
sources:
  - DangUBI_Infra:ansible/roles/monitoring/files/rules/postgresql.yml
  - DangUBI_GitOps:manifests/data/postgresql/postgresql-cluster.yaml
  - DangUBI_GitOps:manifests/infra/storage/postgresql-wal-local-pvs.yaml
  - DangUBI_GitOps:docs/storage.md
  - DangUBI_GitOps:manifests/workloads/cronjob/daily-pipeline.yaml
  - DangUBI_GitOps:manifests/workloads/cronjob/microtrip-purge.yaml
checked: 2026-12-17
---
- `dangubi-data/dangubi-postgresql`은 CloudNativePG 클러스터로 2026-12-14부터 인스턴스 3대(primary 1, replica 2)다. 파드 `dangubi-postgresql-<번호>`가 워커 k8s-worker-3·4·5에 한 대씩 있다. 어느 파드가 primary인지, 어느 노드에 있는지는 바뀔 수 있으므로 `kube_pod_info`와 `cnpg_pg_replication_in_recovery`(1이면 replica)로 확인한다. 로그의 `checkpoint`는 primary, `restartpoint`·`recovery restart point`는 replica에서 나온다. (출처: `postgresql-cluster.yaml`)
- WAL은 데이터 볼륨(80Gi, Cinder `vdb`)과 분리된 워커 VM 안의 15GB 고정 파일(loop 장치, ext4)을 `/mnt/data/postgresql-wal`에 마운트해 쓴다. 노드 메트릭에서 이 마운트포인트가 곧 그 노드에 있는 인스턴스의 WAL 볼륨이다. (출처: `postgresql-wal-local-pvs.yaml`, `docs/storage.md`)
- WAL 설정: `max_wal_size` 4GB, `max_slot_wal_keep_size` 8GB(합계 약 12GB를 기준으로 볼륨을 15GB로 잡았다), `checkpoint_timeout` 15분, `wal_compression` zstd. `max_wal_size`는 강제 상한이 아니라 체크포인트를 시작하는 기준이다. WAL 아카이빙(백업)은 설정되어 있지 않다. (출처: `postgresql-cluster.yaml`)
- replica는 restartpoint가 끝나야 지난 WAL을 지운다. 쓰기가 몰려 primary가 WAL을 빠르게 만들고 replica의 restartpoint가 늦으면, replica의 WAL 볼륨이 12GB 기준을 넘어 찰 수 있다. 이때 primary의 WAL 볼륨은 정상일 수 있으므로 세 노드의 `/mnt/data/postgresql-wal`을 각각 본다. (출처: `postgresql-cluster.yaml`의 WAL 설정 주석)
- 복제는 `synchronous: any 1, dataDurability: preferred`다. 설정 의도는 replica가 없으면 비동기로 바꿔 쓰기를 계속 받는 것이지만, 2026-12-17 재현에서는 스트리밍 중인 replica가 0대가 되자 primary 커밋이 동기 복제 응답(SyncRep)을 기다리며 멈췄다. replica가 모두 끊기면 primary 쓰기 정지를 의심하고 `cnpg_pg_syncrep_max_wait_seconds`를 본다. (출처: `postgresql-cluster.yaml` · `DangUBI_Infra` `rules/postgresql.yml` 주석)
- WAL을 많이 만드는 작업은 `dangubi` 네임스페이스의 배치다. `daily-pipeline`(매일 KST 02:00, 하루치 적재 후 오래된 microtrip 삭제)과 `microtrip-purge`(수동 실행 Job, 이름 `microtrip-purge-manual-<숫자>`, microtrip 대량 삭제)가 있다. WAL 볼륨이 빠르게 줄면 같은 시간대에 이 Job의 파드가 돌았는지(`kube_pod_info{namespace="dangubi"}`)와 그 로그를 확인한다. (출처: `daily-pipeline.yaml`, `microtrip-purge.yaml`)
- replica 로그의 `Failing restore_command on purpose to let streaming replication resume`는 CloudNativePG가 스트리밍 복제로 돌아가려고 내는 정상 메시지다. 장애 근거로 쓰지 않는다. (출처: CloudNativePG replica 동작, 2026-12-14 운영 Loki `dangubi-data` 로그로 확인)
