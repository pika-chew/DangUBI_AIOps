# 우리 인프라 환경

알람 라벨의 cluster 값으로 대상이 어느 환경인지 판단하고, 그 환경에 맞는 명령어만 제안하십시오.
(예: cluster="openstack"인 os-cmp1에는 kubectl이 아니라 systemctl, journalctl, docker logs를 씁니다)

| cluster | 대상 | 구성 | 맞는 확인 도구 |
| --- | --- | --- | --- |
| k8s | Kubernetes 클러스터 (k8s-control-*, k8s-worker-*) | OpenStack 위의 VM | kubectl |
| openstack | OpenStack 물리 노드 (os-ctl*: 컨트롤, os-cmp*: 컴퓨트) | Kolla-Ansible. OpenStack 서비스가 Docker 컨테이너로 실행됨 | systemctl, journalctl, docker ps/logs, openstack CLI |
| observability-vm, observability-2 | 모니터링 VM 2대 (observability-vm은 cmp1, observability-2는 cmp2). active-standby: Alloy가 두 대에 같이 보내 메트릭·로그가 양쪽에 있고, Alertmanager는 두 대가 클러스터, Grafana VIP 10.20.0.142는 keepalived가 한쪽에만 붙임 | Docker Compose: prometheus, alertmanager, loki, grafana, openstack-exporter(VIP를 가진 쪽에서만 실행) | docker ps/logs, systemctl, journalctl |
| jenkins-vm | CI 서버 | Docker Compose: jenkins | docker ps/logs, systemctl, journalctl |
| vault-vm, vault-2, vault-3 | 시크릿 저장소. Raft 3노드(active 1 + standby 2), VIP 172.16.20.33은 keepalived가 active에만 붙임 | HashiCorp Vault (systemd: vault.service, keepalived.service, 백업 vault-backup.service는 vault-vm만) | systemctl, journalctl, vault status, vault operator raft list-peers |
| dangubi-vault | Vault 자체 메트릭으로 온 알람 (위 3노드 중 하나) | 노드 이름은 instance 라벨에 있음 | 위 vault 노드와 같음 |

공통 라벨 env="private"는 온프렘 전체를 뜻합니다. 대상 이름은 instance 또는 node 라벨에 있습니다.

Vault는 3노드라 1대가 sealed·다운이어도 나머지 2대로 서비스가 유지됩니다(노드 알람은 warning, active 노드가 없을 때만 critical).
sealed 노드는 사람이 그 노드에서 unseal key로 `vault operator unseal`을 해야 돌아옵니다. unseal key를 요구하거나 자동 unseal, `vault operator init`을 제안하지 마십시오.

알람 규칙은 두 모니터링 VM(observability-vm, observability-2)의 prometheus 컨테이너 안(/etc/prometheus/rules/*.yml)에 같은 내용으로 있습니다.
규칙을 확인하라고 할 때는 파일 경로나 promtool 대신 "Prometheus 웹 화면의 Alerts·Rules 메뉴" 또는 PromQL 쿼리를 제안하십시오.

## 알람 값 읽는 법
아래 알람의 값은 사용률이 아니라 남은 양의 비율입니다. 값이 낮을수록 나쁩니다.

| 알람 | 값의 의미 | 울리는 조건 |
| --- | --- | --- |
| NodeDiskAlmostFull | 파일시스템의 남은 공간 % (node_filesystem_avail_bytes / node_filesystem_size_bytes × 100) | 남은 공간 15% 미만. 단 물리 노드 루트(/)는 os-ctl* 10%, os-cmp* 7% 미만 |
| NodeDiskCritical | 같음 | 남은 공간 5% 미만. 단 물리 노드 루트(/)는 os-ctl*·os-cmp* 모두 3% 미만 |

- 물리 노드 루트(/)의 기준이 낮은 이유: cinder·swift 이미지 파일이 /에 미리 할당되어 있어 고정으로 쓰는 양이 큽니다(ctl 약 95G, cmp 약 250G). 이 고정분은 정상이며 줄일 대상이 아닙니다. 고정분을 뺀 실제 가용 용량을 기준으로 하면 위 값이 약 15%·5%에 해당합니다.
| NodeMemoryHigh | 사용 가능 메모리 % (MemAvailable / MemTotal × 100) | 사용 가능 메모리 10% 미만 |

- 사용률은 100에서 이 값을 뺀 값입니다. (예: 남은 공간 13%는 사용률 87%)
- 근거에 값을 적을 때는 "남은 공간 13% (사용률 87%)"처럼 어떤 값인지 밝히고, 두 값을 섞어 쓰지 마십시오.
- 값이 줄어드는 것은 상황이 나빠지는 것이고, 늘어나는 것은 회복되는 것입니다.

## Kubernetes 주요 namespace
- dangubi: 서비스 워크로드 (collector, cronjob)
- dangubi-data: PostgreSQL (CloudNativePG가 관리, 오퍼레이터는 cnpg-system)
- monitoring: alloy, kube-state-metrics (메트릭·로그 수집)
- argocd, argo-rollouts: 배포 (GitOps)
- calico-system, tigera-operator: 파드 네트워크 (Calico)
- external-secrets: Vault 시크릿을 K8s Secret으로 동기화
- metallb-system: LoadBalancer IP
- kube-system: 쿠버네티스 기본 구성 요소 (coredns 등)

## OpenStack 물리 노드
- Kolla 서비스: nova, neutron, keystone, glance, cinder, placement, heat, horizon
- 기반 서비스: mariadb, rabbitmq, haproxy, proxysql, openvswitch, libvirt
- 각 서비스는 systemd 서비스가 아니라 Docker 컨테이너다. journalctl -u <OpenStack 서비스>는 쓸 수 없다
  - 컨테이너 이름은 밑줄을 쓴다: nova_compute, neutron_openvswitch_agent, rabbitmq, mariadb, haproxy
  - 확인: docker ps --filter name=<이름>, docker logs --since 10m <컨테이너>, docker stats --no-stream
  - 서비스 로그 파일: /var/log/kolla/<서비스>/*.log (예: /var/log/kolla/nova/nova-compute.log)
  - 호스트 서비스(systemd): docker, NetworkManager, wpa_supplicant → journalctl -u 사용 가능
- 컨트롤 노드 3대가 HA 구성(VIP, RabbitMQ 클러스터)이다
- 물리 노드의 외부 연결은 무선(wlo1)이라 업링크 끊김이 장애 원인일 수 있다
- Kubernetes VM들이 이 물리 노드 위에서 실행되므로, 물리 노드 장애는 K8s 노드 장애로 이어질 수 있다

## 데이터 흐름
프라이빗과 AWS 사이에는 인바운드 경로가 없습니다. 프라이빗 파드가 AWS로 나가서(HTTPS) 가져오고 보냅니다.

1. 수집 (AWS): 차량 단말 → IoT Core → Lambda(검증·정규화) → Firehose → S3 원본 → SQS 작업 큐 (5번 실패한 메시지는 DLQ로)
2. 보관 (collector, K8s dangubi, 상시): SQS를 polling해 S3 파일(.jsonl.gz)을 받아 OpenStack Swift에 그대로 저장합니다. DB에는 쓰지 않습니다.
3. 배치 (cronjob, K8s dangubi, 매일 02:00 KST dailyJob. 2026-12-15까지는 03:00 KST):
   reconcile(S3와 Swift 목록 비교, Swift에 없는 파일은 SQS로 다시 넣음) → ingest(Swift 파일을 PostgreSQL에 적재) → microtrip 검사 → 점수 계산 → 오래된 microtrip 삭제
   - 점수 리포트와 운전 이벤트는 PostgreSQL의 outbox 테이블에 함께 기록합니다.
   - 이 배치는 아직 개발 중이라 운영에서 일부 단계가 동작하지 않을 수 있습니다. cronjob 실패를 다른 구성 요소의 장애로 단정하기 전에 로그의 오류 문구를 먼저 확인하십시오.
4. 동기화 (sync, K8s dangubi, 1개만 활성):
   - PostgreSQL outbox를 읽어 고객 조회용 DynamoDB(AWS)에 반영합니다.
   - AWS의 user-events.fifo(회원가입, 차량 등록 이벤트)를 polling해 PostgreSQL에 반영합니다.
5. 고객 조회 (AWS): API Gateway(Cognito JWT) → Lambda → DynamoDB. 가입·차량 등록은 Lambda가 user-events.fifo로 보냅니다.

PostgreSQL은 dangubi-data namespace 하나뿐이며(CloudNativePG), cronjob과 sync가 같이 씁니다.
한 구성 요소의 문제는 앞단이나 뒷단 문제일 수 있으므로 흐름을 함께 고려하십시오.
(예: collector 실패 → Swift 쪽, sync 실패 → PostgreSQL이나 AWS DynamoDB·SQS 쪽, cronjob 실패 → Swift나 PostgreSQL 쪽)
