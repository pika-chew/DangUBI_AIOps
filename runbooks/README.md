# 런북 작성 안내

`runbooks/<alertname>.md`가 있으면 Holmes 질문 글에 그 파일이, 없으면 `_default.md`가 들어간다 (`app/context/runbook.py`, 최대 8000자).
이 README는 알람 이름이 아니라서 질문 글에 들어가지 않는다.

## 양식

```markdown
# <AlertName>
> 마지막 확인: YYYY-MM-DD · 관련 평가 사례: <case id, 없으면 없음>

## 이 알람의 뜻
- 규칙이 무엇을 재는지, 값 읽는 법

## 우리 환경에서 알아둘 사실
- 사실 한 줄 (출처: 경로 또는 문서, 날짜)

## 확인 순서
1. 무엇을 어떤 쿼리로 보는지

## 착각하기 쉬운 것
- 실제로 오판을 만든 신호와, 왜 원인이 아닌지

## 메트릭·로그로 알 수 없는 것 (missing에 적는다)
- 데이터가 없는 항목과, 사람이 확인할 방법

## 확인 명령 (읽기 전용)
- 운영 검사를 통과하는 명령만
```

## 작성 목록

AI 분석 대상(`ai_analyze="true"`) 알람 12개. 30일 대상 수는 2026-12-15 기준 30일 동안 firing이었던 대상(시계열) 수다.

| 우선 | 알람 | 30일 대상 수 | 주로 어디서 | 상태 | 관련 평가 사례 | 적을 사실 후보 (출처 확인 후) |
|---|---|---|---|---|---|---|
| 1 | KubePodNotReady | 24 | dangubi 15, dangubi-data 9 | 작성 완료 | pending-pg1 | PostgreSQL 인스턴스가 노드에 묶임 (GitOps 매니페스트), WaitForFirstConsumer Pending |
| 2 | NodeDiskAlmostFull | 11 | os-* 루트 7, `/srv/node/swift1` 4 | 작성 완료 | disk-os-cmp1-* (5) | 루트 고정 할당, Swift 저장소 마운트, 평소 오르내림 |
| 3 | KubePodRunningNotReady | 50 | kube-system 16, calico-system 13, metallb 6, monitoring 6 | 작성 완료 | 없음 (2-5 #5 사례 추가 필요) | 같은 노드의 파드가 함께 실패하면 노드부터. 노드별 DaemonSet(calico, metallb speaker, alloy) |
| 4 | KubeJobFailed | 35 | dangubi `daily-pipeline-*`, `reconcile-manual-*` | 작성 완료 | job-daily-pipeline-failed-steps | dailyJob 단계(reconcile → ingest → …), 개발 중이라 실패가 잦음, 수동 실행 Job 이름 규칙 |
| 5 | KubePodCrashLooping | 22 | dangubi(collector, sync), kube-system CSI, dangubi-data | 작성 완료 | 없음 (2-5 #1 사례 추가 필요) | 설정은 external-secrets로 Vault에서 받음 (VAULT_ADDR 사례) |
| 6 | KubeDeploymentReplicasMismatch | 6 | collector, tigera-operator, cinder-csi | 작성 완료 | 없음 (2-5 #2 사례 추가 필요) | collector는 Swift에 저장 → Swift 503이면 NotReady |
| 7 | KubeStatefulSetReplicasMismatch | 4 | argocd, (이전) mongodb·mysql | 작성 제외 | 없음 | GitOps 매니페스트에 StatefulSet이 없다. Argo CD 컨트롤러는 Infra에서 별도로 관리한다. |
| 8 | NodeMemoryHigh | 2 | os-ctl1, os-ctl2 | 작성 완료 | memory-os-ctl1-threshold-recovery | 컨트롤 노드에 Kolla 서비스가 몰림, 값은 사용 가능 % |
| 9 | HostOomKill | 0 | - | 초안 | 없음 | 발화 시 커널 로그와 컨테이너 종료 상태 대조 |
| 10 | EtcdSlowDisk | 0 | - | 초안 | 없음 | 발화 시 etcd 멤버별 WAL 동기화 지연과 저장 장치 확인 |
| 11 | KubeAPIErrorsHigh | 0 | - | 초안 | 없음 | 발화 시 API 서버별 5xx 비율과 요청량 확인 |
| 12 | NodeDiskCritical | - | `k8s-worker-4` `/mnt/data/postgresql-wal` (2026-12-12) | 작성 완료 | disk-critical-postgresql-wal | 2026-12-17에 AI 분석 대상으로 추가. 발화하면 AlmostFull을 억제한다. WAL 마운트는 PostgreSQL 사실 카드 참조 |

- 작성 상태는 문서 작성 여부를 나타낸다. 4번과 8번의 재현 사례는 평가 브랜치에 있다. 3·5·6번은 기존 통합 테스트 2-5의 #5·#1·#2를 활용한다.
- 9~11번은 최근 30일 발화 이력이 0건인 상태에서 운영 설정을 근거로 작성한 초안이다. 실제 발화가 확인되면 현장 기록으로 확인 절차를 검증한다.
