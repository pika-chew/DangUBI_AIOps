# KubeJobFailed
> 마지막 확인: 2026-12-17 · 관련 평가 사례: job-daily-pipeline-failed-steps

## 이 알람의 뜻
- `kube_job_failed{condition="true"} == 1`이면 대기 시간 없이 발화한다. Job의 최종 `Failed` 조건을 본다. 실패 Job이 TTL로 삭제되면 알람 시계열이 사라질 수 있으므로 이후 실행 결과로 복구 여부를 확인한다. (출처: 운영 Prometheus `/api/v1/rules?type=alert`, 2026-12-15 · `DangUBI_Infra/ansible/roles/monitoring/files/rules/kubernetes.yml`)

## 우리 환경에서 알아둘 사실
- `dangubi`의 `daily-pipeline`은 매일 02:00 KST(2026-12-16부터. 그 전에는 03:00 KST)에 전날(KST) 데이터를 처리한다. `dailyJob` 순서는 reconcile → 복사 대기 → ingest → microtrip 검사 → score → microtrip 삭제다. 선언된 `backoffLimit`은 0, 실행 제한은 7,200초, 종료 후 정리 TTL은 3,600초다. (출처: `DangUBI_GitOps/manifests/workloads/cronjob/daily-pipeline.yaml`, 2026-12-17 · 일정 변경 커밋 `7ce6a0d`)
- 파이프라인 직접 실행 예시는 `daily-pipeline-manual-*` 또는 날짜 지정 `daily-pipeline-YYYYMMDD`다. 운영 이력에 `reconcile-manual-*`도 관측됐다. 단독 `reconcile` 템플릿은 스케줄이 중지돼 있고, `reconcileJob`에 `targetDate=YYYY-MM-DD`(UTC)를 인자로 넘겨야 한다. 실행 종류와 처리 날짜는 실제 Job의 소유자와 인자에서 확인한다. (출처: `DangUBI_GitOps/manifests/workloads/cronjob/daily-pipeline.yaml`, `reconcile.yaml` · 운영 Prometheus `ALERTS`, 2026-12-15)

## 확인 순서
1. 알람의 `namespace`, `job_name`을 `NS`, `JOB`에 대입한다. `kube_job_failed{namespace="NS",job_name="JOB",condition="true"}`를 조회해 실패 시각과 `reason` 라벨을 확인한다. Job이 남아 있으면 `describe job`으로 `Failed` 조건의 메시지, 소유자, 실행 인자를 본다. (출처: 운영 Prometheus 알람 규칙 · 위 GitOps Job 템플릿)
2. LogQL `{namespace="NS",pod=~"JOB-.*"}`로 실패 시각 전후의 파드 로그를 조회한다. Job 종료 사유와 함께 마지막으로 시작한 배치 단계, 해당 단계의 오류, 파드 컨테이너 종료 사유를 대조한다. 예를 들어 `DeadlineExceeded`가 관측되면 종료 시각과 마지막 진행 단계의 로그를 함께 본다. (출처: Infra 규칙의 `log_query` · 운영 Prometheus `ALERTS`, 2026-12-15)

## 착각하기 쉬운 것
- 확인된 오판 기록 없음. (출처: `runbooks/README.md` 작성 목록 · `docs/implementation.md` 2-5 비교 결과, 2026-12-15)

## 메트릭·로그로 알 수 없는 것 (missing에 적는다)
- 실패 단계, 처리 날짜, 최초 오류를 확인할 수 없으면 필요한 자료를 구체적으로 적는다. Job과 파드가 정리된 경우 당시 Job 상태·실행 인자나 보존된 배치 로그가 필요하다. (출처: 위 GitOps Job 템플릿의 TTL 설정 · `prompts/holmes_investigation.md`)

## 확인 명령 (읽기 전용)
- `NS`, `JOB`은 알람 라벨에서, `POD`와 `CONTAINER`는 Job이 만든 파드에서 확인한다.

```sh
kubectl -n "$NS" describe job "$JOB"
kubectl -n "$NS" get pods -l "batch.kubernetes.io/job-name=$JOB"
kubectl -n "$NS" logs "$POD" -c "$CONTAINER" --timestamps
```
