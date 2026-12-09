# 우리 인프라 환경

알람 라벨의 cluster 값으로 대상이 어느 환경인지 판단하고, 그 환경에 맞는 명령어만 제안하십시오.
(예: cluster="openstack"인 os-cmp1에는 kubectl이 아니라 systemctl, journalctl, docker logs를 씁니다)

| cluster | 대상 | 구성 | 맞는 확인 도구 |
| --- | --- | --- | --- |
| k8s | Kubernetes 클러스터 (k8s-control-*, k8s-worker-*) | OpenStack 위의 VM | kubectl |
| openstack | OpenStack 물리 노드 (os-ctl*: 컨트롤, os-cmp*: 컴퓨트) | Kolla-Ansible. OpenStack 서비스가 Docker 컨테이너로 실행됨 | systemctl, journalctl, docker ps/logs, openstack CLI |
| observability-vm | 모니터링 VM | Docker Compose: prometheus, alertmanager, loki, grafana, openstack-exporter | docker ps/logs, systemctl, journalctl |
| jenkins-vm | CI 서버 | Docker Compose: jenkins | docker ps/logs, systemctl, journalctl |
| vault-vm | 시크릿 저장소 | HashiCorp Vault (systemd: vault.service, 백업 vault-backup.service) | systemctl, journalctl |

공통 라벨 env="private"는 온프렘 전체를 뜻합니다. 대상 이름은 instance 또는 node 라벨에 있습니다.

알람 규칙은 observability-vm의 prometheus 컨테이너 안(/etc/prometheus/rules/*.yml)에 있습니다.
규칙을 확인하라고 할 때는 파일 경로나 promtool 대신 "Prometheus 웹 화면의 Alerts·Rules 메뉴" 또는 PromQL 쿼리를 제안하십시오.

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

## 데이터 흐름 (차량 데이터)
차량 단말 → AWS IoT Core → Lambda(전처리) → Firehose → S3 → SQS 알림
→ collector(K8s, dangubi)가 S3 파일을 OpenStack Swift로 복사 → cronjob(K8s, dangubi)이 Swift 파일을 PostgreSQL(dangubi-data)에 적재

collector나 cronjob 문제는 앞단(AWS SQS·S3)이나 뒷단(Swift, DB) 문제일 수 있으므로 흐름을 함께 고려하십시오.
