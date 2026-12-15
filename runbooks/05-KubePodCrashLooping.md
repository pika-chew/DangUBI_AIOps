# KubePodCrashLooping
> 마지막 확인: 2026-12-15 · 관련 평가 사례: 없음

## 이 알람의 뜻
- `kube_pod_container_status_waiting_reason{reason="CrashLoopBackOff"} == 1`이 2분간 지속되면 발화한다. 알람의 `namespace`, `pod`, `container` 라벨로 반복 재시작 중인 컨테이너를 찾고, 직전 종료 사유와 로그를 확인한다. (출처: 운영 Prometheus `/api/v1/rules?type=alert`, 2026-12-15 · `DangUBI_Infra/ansible/roles/monitoring/files/rules/kubernetes.yml`)

## 우리 환경에서 알아둘 사실
- `dangubi`의 collector는 `collector-config`와 `collector-cloud-cred`를, sync는 `sync-config`, `sync-db-cred`, `sync-aws-cred`를 `envFrom`으로 읽는다. 이 자격 증명 Secret은 각 ExternalSecret이 `SecretStore/vault`에서 동기화한다. (출처: `DangUBI_GitOps/manifests/workloads/{collector,sync}/deployment.yaml`, `collector/externalsecret.yaml`, `sync/{db,aws}-externalsecret.yaml`, 2026-12-15)
- 2026-12-10 `dangubi/sync-*`의 `dangubi-sync`는 `load config: VAULT_ADDR: required`를 반복해 남겼고 재시작 횟수가 3 → 4 → 5로 늘었다. 그 실행에서는 필수 환경 변수가 빠져 시작 시 설정 로드가 실패했다. (출처: `docs/implementation.md` 2-3 운영 검증 및 2-5 #1)

## 확인 순서
1. 알람 라벨로 컨테이너를 한정한다. 알람 전후 `kube_pod_container_status_waiting_reason{reason="CrashLoopBackOff"}`와 `kube_pod_container_status_restarts_total`을 같은 `namespace`, `pod`, `container`로 조회한다. 파드가 남아 있으면 `describe pod`의 해당 컨테이너 `Last State`에서 `Reason`, `Exit Code`, 종료 시각을 확인한다. (출처: 운영 알람 규칙 · `docs/implementation.md`의 재시작 확인 기록)
2. Loki에서 `{namespace="NS",pod="POD",container="CONTAINER"}`를 직전 종료 시각 중심으로 조회한다. 파드가 남아 있으면 `kubectl logs --previous`로 해당 컨테이너의 직전 실행 로그를 확인한다. (출처: 운영 알람의 `log_query` · `prompts/holmes_investigation.md`)
3. collector·sync 로그에 필수 설정이 빠졌다고 나오면 배포의 `envFrom`과 ConfigMap 키 또는 ExternalSecret의 대상 키를 대조한다. Secret 경로는 ExternalSecret의 `Ready` 상태와 조건 메시지로 확인한다. (출처: 위 GitOps 매니페스트 · `DangUBI_GitOps/docs/bootstrap.md`의 ExternalSecret 확인 절차)

## 착각하기 쉬운 것
- 확인된 오판 기록 없음. (출처: `docs/implementation.md` 2-5 #1 비교 결과, 2026-12-15)

## 메트릭·로그로 알 수 없는 것 (missing에 적는다)
- 직전 실행 로그나 컨테이너 종료 상태가 사라졌으면 어느 컨테이너의 어떤 시각 자료가 필요한지 적는다. 설정 주입 실패를 추적 중이면 실제 배포의 참조 키와 당시 ExternalSecret 상태 중 빠진 항목을 적는다. (출처: `prompts/holmes_investigation.md` · 위 GitOps 매니페스트)

## 확인 명령 (읽기 전용)
- `NS`, `POD`, `CONTAINER`는 알람 라벨에서, `EXTERNAL_SECRET`은 해당 배포의 설정 참조에서 확인한다.

```sh
kubectl -n "$NS" describe pod "$POD"
kubectl -n "$NS" logs "$POD" -c "$CONTAINER" --previous --timestamps
kubectl -n "$NS" get externalsecret "$EXTERNAL_SECRET" -o jsonpath='{.status.conditions}'
```
