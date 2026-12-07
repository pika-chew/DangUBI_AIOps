# 0단계: 사전 준비 체크리스트

에이전트 코드를 만들기 전에 **사람이 직접** 준비하는 것들이다. 실행은 모두 직접 하고, 이 문서는 순서와 값만 정리한다.

> 이 레포는 공개(PUBLIC) 레포다. 액세스 키, Slack 토큰, AWS 계정 ID를 이 문서나 커밋에 넣지 않는다. 아래 `<ACCOUNT_ID>` 같은 자리표시자는 콘솔에서 입력할 때만 실제 값으로 바꾼다.

**완료 조건:** 모니터링 VM에서 Bedrock Converse 호출 1회 성공 + Slack 테스트 메시지 1회 전송 성공

---

## 1. Bedrock 모델 접근 확인 (서울 리전)

- [x] AWS 콘솔 리전을 **아시아 태평양(서울) ap-northeast-2**로 맞춘다
- [x] Bedrock → Model catalog에서 **Amazon Nova 2 Lite**를 찾는다
- [x] Playground에서 Nova 2 Lite를 1회 호출해 본다
  - Amazon이 직접 제공하는 모델이라 Anthropic 모델과 달리 사용 목적 양식이나 AWS Marketplace 구독이 필요 없다
- [x] Bedrock → Cross-region inference(추론 프로파일)에서 Nova 2 Lite의 **global 프로파일 ID**를 확인한다
  - 지시서 2.3에는 `global.amazon.nova-2-lite-v1:0`로 적혀 있다. 콘솔 값과 다르면 알려준다 (지시서와 아래 IAM 정책을 같이 고친다)

> **Claude Haiku 5.5는 나중에 다시 시도한다.** 2026-12-07 기준 이 계정에서 Playground 호출 시 `AccessDeniedException: anthropic.claude-haiku-5-5 is not available for this account`가 발생했다. 같은 계정에서 Claude Haiku 4.5는 호출된다 (Anthropic 모델 사용 자체는 가능). Haiku 5.5가 열리면 모델 ID와 IAM 정책만 바꾸면 된다.

> **global 추론 프로파일이란?** 요청을 서울에서 받되, 실제 모델 실행은 여유 있는 다른 리전에서 할 수 있게 해 주는 경로다. 처리 용량이 크고 안정적이지만 데이터가 해외 리전에서 처리될 수 있다. 그래서 지시서 4.2의 마스킹이 필요하다.

---

## 2. 에이전트 전용 IAM 사용자 만들기 (콘솔에서)

- [x] IAM → 사용자 생성. 이름: `ubi-aiops`
  - 콘솔 로그인 권한은 주지 않는다 (프로그램 접근용)
  - Terraform으로 만들지 않는 이유: 액세스 키가 Terraform state 파일에 평문으로 남기 때문
- [x] 아래 정책을 **인라인 정책**으로 붙인다. 이름: `ubi-aiops-bedrock-invoke`
- [x] 보안 자격 증명 → 액세스 키 생성 (사용 사례: "AWS 외부에서 실행되는 애플리케이션")
- [x] 액세스 키는 **비밀번호 관리자 등 안전한 곳에만** 저장한다. 대화, 메모장, 레포에 붙여 넣지 않는다
  - 1단계에서 infra 레포의 ansible-vault 파일로 옮긴다

### IAM 정책 (Bedrock 호출만)

```json
{
  "Version": "2012-10-17",
  "Statement": [
    {
      "Sid": "InvokeNovaLiteGlobalProfile",
      "Effect": "Allow",
      "Action": "bedrock:InvokeModel",
      "Resource": "arn:aws:bedrock:ap-northeast-2:<ACCOUNT_ID>:inference-profile/global.amazon.nova-2-lite-v1:0"
    },
    {
      "Sid": "InvokeNovaLiteViaProfileRegional",
      "Effect": "Allow",
      "Action": "bedrock:InvokeModel",
      "Resource": "arn:aws:bedrock:ap-northeast-2::foundation-model/amazon.nova-2-lite-v1:0",
      "Condition": {
        "StringLike": {
          "bedrock:InferenceProfileArn": "arn:aws:bedrock:ap-northeast-2:<ACCOUNT_ID>:inference-profile/global.amazon.nova-2-lite-v1:0"
        }
      }
    },
    {
      "Sid": "InvokeNovaLiteViaProfileGlobal",
      "Effect": "Allow",
      "Action": "bedrock:InvokeModel",
      "Resource": "arn:aws:bedrock:::foundation-model/amazon.nova-2-lite-v1:0",
      "Condition": {
        "StringEquals": {
          "aws:RequestedRegion": "unspecified"
        },
        "StringLike": {
          "bedrock:InferenceProfileArn": "arn:aws:bedrock:ap-northeast-2:<ACCOUNT_ID>:inference-profile/global.amazon.nova-2-lite-v1:0"
        }
      }
    }
  ]
}
```

**문장별 의미**

| Sid | 의미 |
| --- | --- |
| `InvokeNovaLiteGlobalProfile` | 서울 리전의 Nova 2 Lite global 추론 프로파일을 호출할 수 있다 |
| `InvokeNovaLiteViaProfileRegional` | 프로파일이 서울 리전의 모델로 요청을 보낼 때 허용한다. **프로파일을 거칠 때만** 허용된다 (Condition) |
| `InvokeNovaLiteViaProfileGlobal` | 프로파일이 다른 리전으로 요청을 보낼 때 허용한다. global 프로파일은 리전이 정해지지 않아 ARN에 리전이 비어 있다 |

- Converse API는 권한상 `bedrock:InvokeModel`로 확인한다. 스트리밍(`ConverseStream`)은 쓰지 않으므로 `InvokeModelWithResponseStream`은 넣지 않았다
- 모델 ID는 1번에서 확인한 콘솔 값과 정확히 같아야 한다. 다르면 세 문장의 ARN을 모두 고친다
- 나중에 Haiku 5.5로 바꿀 때는 ARN의 `amazon.nova-2-lite-v1:0`을 Haiku 5.5의 모델 ID로 바꾸고, 사용자가 Marketplace 구독 권한 없이 쓰도록 관리자가 먼저 Playground에서 1회 호출해 둔다
- **3단계에서 추가할 권한** (지금은 넣지 않음): `sqs:ReceiveMessage`, `sqs:DeleteMessage`, `sqs:GetQueueAttributes`(해당 큐만), `cloudwatch:GetMetricData`, `logs:StartQuery`, `logs:GetQueryResults`(관련 로그 그룹만)

---

## 3. Slack 앱과 AI 알람 채널

- [x] https://api.slack.com/apps → **Create New App** → From scratch. 이름: `DangUBI AIOps`
- [x] OAuth & Permissions → **Bot Token Scopes**에 아래만 추가한다

  | Scope | 용도 |
  | --- | --- |
  | `chat:write` | 메시지 전송(`chat.postMessage`)과 수정(`chat.update`, 반복 횟수 갱신) |

  - 봇을 채널에 직접 초대하므로 `chat:write.public`(초대 없이 공개 채널에 쓰기)은 필요 없다
  - 기존 알람 채널의 Incoming Webhook은 건드리지 않는다
- [x] **Install to Workspace** → Bot User OAuth Token(`xoxb-`로 시작) 발급
  - 액세스 키와 마찬가지로 안전한 곳에만 저장한다
- [x] Slack에서 AI 알람 채널을 만든다. 이름 예시: `#ubi-ai-alerts`
- [x] 채널에서 `/invite @DangUBI AIOps`로 봇을 초대한다
- [x] 채널 이름 클릭 → 맨 아래의 **채널 ID**(`C`로 시작)를 확인한다
  - 채널 ID는 비밀값이 아니므로 지시서 2.3 "Slack AI 알람 채널 ID"에 적는다. 채널 ID만으로는 아무것도 할 수 없고, 메시지를 보내려면 Bot Token이 있어야 한다

---

## 4. 모니터링 VM 아웃바운드 확인

observability-vm에 접속해서 실행한다. **응답 코드가 나오면 통신은 되는 것**이다 (타임아웃이면 방화벽·보안그룹·라우팅 문제).

```bash
# Bedrock 엔드포인트: 403이나 404가 나오면 정상 (인증 없이 보냈기 때문)
curl -sS -o /dev/null -w "bedrock: %{http_code}\n" --max-time 10 https://bedrock-runtime.ap-northeast-2.amazonaws.com

# Slack API: 200과 {"ok":true}가 나오면 정상
curl -sS --max-time 10 https://slack.com/api/api.test; echo
```

- [x] 두 명령 모두 타임아웃 없이 응답이 온다 (2026-12-07 확인: bedrock 404, slack `{"ok":true}`)

---

## 5. 완료 조건 확인

모니터링 VM에서 실행한다. 키를 입력할 때 `read -rs`를 쓰면 **화면과 셸 히스토리에 키가 남지 않는다.**
AWS CLI를 VM에 설치하지 않도록 공식 Docker 이미지(`amazon/aws-cli`)를 쓴다.

### 5.1 Bedrock Converse 1회 호출

```bash
read -rs -p "AWS_ACCESS_KEY_ID: " AWS_ACCESS_KEY_ID; echo
read -rs -p "AWS_SECRET_ACCESS_KEY: " AWS_SECRET_ACCESS_KEY; echo
export AWS_ACCESS_KEY_ID AWS_SECRET_ACCESS_KEY

docker run --rm \
  -e AWS_ACCESS_KEY_ID -e AWS_SECRET_ACCESS_KEY -e AWS_REGION=ap-northeast-2 \
  amazon/aws-cli bedrock-runtime converse \
  --model-id global.amazon.nova-2-lite-v1:0 \
  --messages '[{"role":"user","content":[{"text":"한 문장으로 자기소개 해줘"}]}]'
```

- [x] 응답 JSON의 `output.message.content[0].text`에 답변이 있고, `usage`에 토큰 수가 나온다

**자주 나오는 오류**

| 오류 | 원인 |
| --- | --- |
| `AccessDeniedException` (inference-profile) | 정책의 계정 ID나 프로파일 ID가 다르다 |
| `AccessDeniedException` (foundation-model) | 정책의 2·3번째 문장(모델 ARN, Condition)이 실제 모델 ID와 안 맞는다 |
| `ValidationException` (model identifier) | `--model-id`가 콘솔의 프로파일 ID와 다르다 |

### 5.2 Slack 테스트 메시지 1회 전송

```bash
read -rs -p "SLACK_BOT_TOKEN: " SLACK_BOT_TOKEN; echo
SLACK_CHANNEL_ID=C0CQ39GJNJD   # AI 알람 채널 (지시서 2.3)

curl -sS -X POST https://slack.com/api/chat.postMessage \
  -H "Authorization: Bearer $SLACK_BOT_TOKEN" \
  -H "Content-Type: application/json; charset=utf-8" \
  -d "{\"channel\":\"$SLACK_CHANNEL_ID\",\"text\":\"[테스트] AI 알람 채널 연결 확인\"}"; echo
```

- [x] 응답에 `"ok":true`가 있고, AI 알람 채널에 메시지가 보인다

**자주 나오는 오류:** `not_in_channel`(봇 초대 안 함), `channel_not_found`(채널 ID 오타), `invalid_auth`(토큰 오타), `missing_scope`(`chat:write` 누락 후 재설치 안 함)

### 5.3 정리

```bash
unset AWS_ACCESS_KEY_ID AWS_SECRET_ACCESS_KEY SLACK_BOT_TOKEN
```

---

## 6. 끝나면 기록할 것

- [x] 지시서 2.3 "Slack AI 알람 채널 ID"에 채널 ID를 적는다
- [ ] 콘솔의 Nova 2 Lite 프로파일 ID가 `global.amazon.nova-2-lite-v1:0`와 다르면 지시서 2.3과 이 문서의 정책을 고친다
- [ ] 액세스 키와 Slack 토큰은 1단계에서 infra 레포의 `vault.yml`에 넣을 때까지 안전한 곳에만 보관한다
