// DangUBI AIOps(AI 알람 분석 에이전트) CI/CD 파이프라인 (Multibranch Pipeline + GitHub Branch Source)
//
// 실행 범위 (develop 없이 작업 브랜치 → main으로 바로 머지)
//   - 작업 브랜치 → main PR : Secret Scan → Test → SCA
//   - main 머지             : 위 단계 + Plan Images → Image Build & Scan → Push to GHCR → Sync Infra
//
// 이미지 2개 (같은 파이프라인, 바뀐 쪽만 빌드)
//   - 에이전트(IMAGE_REPO, Dockerfile)와 LiteLLM 마스킹 프록시(LITELLM_IMAGE_REPO, llm_proxy/Dockerfile)
//   - Plan Images가 infra 파일에 기록된 이미지 태그(= 빌드한 커밋)와 지금 커밋을 이미지별 경로로 비교해
//     바뀐 이미지만 빌드한다. 안 바뀐 이미지는 infra 값을 그대로 두어 컨테이너가 쓸데없이 재시작되지 않게 한다
//   - 공용 마스킹 파일(app/masking.py, config/masking.yaml)이 바뀌면 둘 다 빌드한다 (두 경로의 규칙이 같아야 함)
//   - infra에 값이 없거나(첫 릴리스) 기록된 커밋을 찾을 수 없으면 그 이미지는 빌드한다 (안전한 쪽)
//
// [중요]
// 어떤 브랜치/PR에서 빌드가 시작될지는 이 파일이 아니라 Jenkins Multibranch Job의
// Branch Sources 설정이 정한다. Collector Job과 같이 브랜치는 main만, PR은 "타깃과 머지한 상태"로 탐색한다.
//
// 빌드 구조 (Collector와 같은 나눔)
//   PR에서는 이미지를 만들지 않고, 파이썬 패키지 목록(requirements.txt)의 취약점만 검사한다(SCA).
//   이미지는 main에서만 만들어 OS 패키지까지 검사한 뒤 GHCR에 push한다.
//   Dockerfile 문제는 main 빌드에서 드러나지만, 배포는 사람이 ansible을 실행할 때라 운영에는 바로 영향이 없다.
//
// 배포 방식
//   main 빌드는 이미지를 GHCR에 push한 뒤, infra 레포의 INFRA_IMAGE_FILE을 새 태그·digest로 다시 써서 main에 push한다.
//   모니터링 VM 반영은 사람이 ansible-playbook playbooks/monitoring.yml을 실행할 때 일어난다
//   (Lambda 파이프라인이 IaC 파일까지만 고치는 것과 같은 경계).
//
// Jenkins에는 docker CLI만 있으므로, 도구는 단계마다 공식 컨테이너 이미지로 실행한다.
//
// 사전 준비
//  - Jenkins Credentials: GHCR_CRED_ID (Collector와 같은 것. password = GitHub PAT, 권한 write:packages)
//  - Jenkins Credentials: INFRA_CRED_ID (Lambda와 같은 것. password = DangUBI_Infra contents 쓰기 권한 토큰)
//  - Slack: Manage Jenkins → System → Slack (Collector와 같은 설정)
//
// Slack 알림 (빌드가 끝났을 때 결과만 한 번 보낸다)
//  - main : 모든 결과 — 성공, infra 갱신 실패, 실패, 중단
//  - PR   : 성공(직전이 실패였으면 "이전 실패 해결" 표시), 실패

pipeline {
    agent any

    options {
        disableConcurrentBuilds()                 // 같은 브랜치 빌드가 겹치지 않게 (infra push 충돌 방지)
        timestamps()
        timeout(time: 20, unit: 'MINUTES')
        buildDiscarder(logRotator(numToKeepStr: '30'))
    }

    environment {
        APP_NAME         = 'dangubi-aiops'

        // ===== 이미지 =====
        REGISTRY         = 'ghcr.io'
        IMAGE_REPO       = "${REGISTRY}/pika-chew/dangubi-aiops"         // GHCR 이미지 이름은 소문자만 가능
        LITELLM_IMAGE_REPO = "${REGISTRY}/pika-chew/dangubi-aiops-litellm"
        IMAGE_PLATFORM   = 'linux/amd64'                               // 모니터링 VM 아키텍처
        GHCR_CRED_ID     = 'ghcr-push'

        // 이미지별로 "이 경로가 바뀌면 다시 빌드"하는 목록 (git diff 경로, 공백으로 구분)
        // 각 Dockerfile이 COPY하는 것과 맞춘다. config/는 에이전트가 통째로 넣으므로 masking.yaml도 포함된다
        AGENT_PATHS      = 'Dockerfile .dockerignore requirements.txt app prompts runbooks facts config'
        LITELLM_PATHS    = 'llm_proxy .dockerignore app/__init__.py app/masking.py config/masking.yaml'

        // ===== infra 레포 갱신 (main에 직접 push) =====
        INFRA_REPO_URL   = 'https://github.com/pika-chew/DangUBI_Infra.git'
        INFRA_BRANCH     = 'main'
        // Ansible이 group_vars/monitoring 폴더의 파일을 모두 읽으므로 새 파일 하나로 둔다 (다른 설정과 섞이지 않게)
        INFRA_IMAGE_FILE = 'ansible/inventory/group_vars/monitoring/ai_analyzer_image.yml'
        INFRA_CRED_ID    = 'github-infra-push'

        // pip 다운로드 캐시. PR 코드가 남긴 캐시가 main 빌드에 섞이지 않도록 나눈다
        PIP_CACHE        = "${env.BRANCH_NAME == 'main' ? 'ci-pip-cache-aiops-main' : 'ci-pip-cache-aiops-ci'}"

        // 도구 컨테이너용 네트워크 (MTU 1450). 기본 브리지(MTU 1500)는 VM NIC(1450)보다 커서
        // 외부 HTTPS 핸드셰이크가 멈춘다 (pip, Trivy DB 다운로드가 timeout)
        CI_NETWORK       = 'ci-net-mtu1450'

        SLACK_CHANNEL    = '#jenkins'
        REPORT_DIR       = 'reports'

        // 도구 이미지 (버전을 고정해 빌드를 재현 가능하게 유지)
        // PYTHON_IMAGE는 Dockerfile과 같은 python:3.12-slim
        PYTHON_IMAGE     = 'python:3.12-slim'
        DOCKER_IMAGE     = 'docker:27.3.1-cli'
        TRIVY_IMAGE      = 'aquasec/trivy:0.58.1'
        GITLEAKS_IMAGE   = 'zricethezav/gitleaks:v8.21.2'
    }

    stages {
        stage('Prepare') {
            steps {
                script {
                    env.IMAGE_TAG = env.GIT_COMMIT.take(7)
                    env.COMMIT_SUBJECT = sh(script: 'git log -1 --format=%s', returnStdout: true).trim()
                    env.COMMIT_AUTHOR = sh(script: 'git log -1 --format=%an', returnStdout: true).trim()
                    if (env.CHANGE_ID) {
                        env.BUILD_KIND = "PR #${env.CHANGE_ID}: ${env.CHANGE_BRANCH} → ${env.CHANGE_TARGET}"
                    } else {
                        env.BUILD_KIND = "Push/Merge: ${env.BRANCH_NAME}"
                    }
                    currentBuild.description = "${env.BUILD_KIND} (${env.IMAGE_TAG})"
                }
                sh 'mkdir -p "$REPORT_DIR"'

                // 이미 있으면 그대로 쓰고, 다른 빌드가 동시에 만들어도 통과
                sh '''
                    docker network inspect "$CI_NETWORK" > /dev/null 2>&1 \
                        || docker network create --opt com.docker.network.driver.mtu=1450 "$CI_NETWORK" > /dev/null \
                        || docker network inspect "$CI_NETWORK" > /dev/null
                '''

                // pip 캐시 볼륨. 새 볼륨은 root 소유라 테스트 컨테이너(jenkins 사용자)가 쓸 수 있게 소유자를 맞춘다
                sh '''
                    docker volume create "$PIP_CACHE" > /dev/null
                    docker run --rm -u 0 -v "$PIP_CACHE:/cache" "$PYTHON_IMAGE" chown "$(id -u):$(id -g)" /cache
                '''
            }
            post { failure { recordFailedStage() } }
        }

        // 찾은 비밀값은 리포트에 가려서(--redact) 남긴다. 오탐 예외는 .gitleaksignore
        stage('Secret Scan') {
            steps {
                inContainer(env.GITLEAKS_IMAGE) {
                    sh 'gitleaks detect --source . --no-banner --redact --report-path "$REPORT_DIR/gitleaks.json"'
                }
            }
            post { failure { recordFailedStage() } }
        }

        // 테스트는 Bedrock·Slack·Prometheus·Loki를 모두 mock으로 대신해서 외부 서비스가 필요 없다
        stage('Test') {
            steps {
                inContainer(env.PYTHON_IMAGE, "-v ${env.PIP_CACHE}:/pip-cache -e PIP_CACHE_DIR=/pip-cache -e PIP_DISABLE_PIP_VERSION_CHECK=1") {
                    // 워크스페이스 안에 가상환경을 만든다 (컨테이너의 시스템 파이썬은 jenkins 사용자가 쓸 수 없다)
                    sh '''
                        python -m venv .ci-venv
                        .ci-venv/bin/pip install -q -r requirements-dev.txt
                        .ci-venv/bin/python -m pytest -q -p no:cacheprovider --junitxml="$REPORT_DIR/junit.xml"
                    '''
                }
            }
            post {
                always {
                    script {
                        // 실패 알림에 붙일 테스트 개수 (설치 실패 등으로 결과 파일이 없으면 null)
                        def result = junit allowEmptyResults: true, testResults: "${env.REPORT_DIR}/junit.xml"
                        if (result) {
                            env.TEST_FAIL_COUNT = result.failCount.toString()
                            env.TEST_TOTAL_COUNT = result.totalCount.toString()
                        }
                    }
                }
                failure { recordFailedStage() }
            }
        }

        // 실행에 쓰는 파이썬 패키지(requirements.txt, 버전 고정)의 취약점. Test 단계가 만든 가상환경은 검사하지 않는다
        // (requirements-dev.txt의 테스트 도구는 이미지에 들어가지 않으므로 대상이 아니다)
        stage('SCA') {
            steps {
                inContainer(env.TRIVY_IMAGE) {
                    trivyScan('trivy-sca.txt', 'fs --scanners vuln --severity HIGH,CRITICAL --skip-dirs .ci-venv .')
                }
            }
            post { failure { recordFailedStage() } }
        }

        // ───────────────────── main 이미지 릴리스 ─────────────────────
        stage('Release') {
            when { branch 'main' }
            stages {
                // infra 파일에 기록된 이미지(태그 = 그 이미지를 빌드한 커밋)와 지금 커밋을 비교해 빌드할 이미지를 정한다
                stage('Plan Images') {
                    steps {
                        script {
                            def refs = [:]
                            withInfraRepo { infraDir ->
                                def path = "${infraDir}/${env.INFRA_IMAGE_FILE}"
                                refs = parseImageRefs(fileExists(path) ? readFile(path) : '')
                            }
                            def agent = planImage('에이전트', refs['ai_analyzer_image'], env.AGENT_PATHS)
                            def litellm = planImage('LiteLLM', refs['ai_litellm_image'], env.LITELLM_PATHS)
                            // 빌드하지 않는 이미지는 기존 값을 그대로 infra에 다시 쓴다 (빌드하면 Push 단계가 새 값으로 바꾼다)
                            env.BUILD_AGENT = agent.build.toString()
                            env.AGENT_REF = agent.old ?: ''
                            env.AGENT_REASON = agent.reason
                            env.BUILD_LITELLM = litellm.build.toString()
                            env.LITELLM_REF = litellm.old ?: ''
                            env.LITELLM_REASON = litellm.reason
                        }
                    }
                    post { failure { recordFailedStage() } }
                }

                // 이미지에는 OS 패키지(Debian)와 파이썬 패키지가 함께 있어 Trivy가 둘 다 검사한다
                stage('Image Build & Scan') {
                    when { expression { anyImageToBuild() } }
                    steps {
                        script {
                            if (env.BUILD_AGENT == 'true') {
                                buildAndScan(env.IMAGE_REPO, 'Dockerfile', 'trivy-image-agent.txt')
                            }
                            if (env.BUILD_LITELLM == 'true') {
                                buildAndScan(env.LITELLM_IMAGE_REPO, 'llm_proxy/Dockerfile', 'trivy-image-litellm.txt')
                            }
                        }
                    }
                    post { failure { recordFailedStage() } }
                }

                stage('Push to GHCR') {
                    when { expression { anyImageToBuild() } }
                    steps {
                        // 로그인 정보는 워크스페이스 안의 DOCKER_CONFIG에 두고, 빌드가 끝나면 cleanWs로 지운다
                        withEnv(["DOCKER_CONFIG=${env.WORKSPACE}/.docker"]) {
                            withCredentials([usernamePassword(credentialsId: env.GHCR_CRED_ID,
                                                              usernameVariable: 'GHCR_USER', passwordVariable: 'GHCR_TOKEN')]) {
                                withDocker {
                                    sh '''
                                        mkdir -p "$DOCKER_CONFIG"
                                        echo "$GHCR_TOKEN" | docker login "$REGISTRY" -u "$GHCR_USER" --password-stdin
                                    '''
                                    script {
                                        if (env.BUILD_AGENT == 'true') {
                                            env.AGENT_REF = pushImage(env.IMAGE_REPO)
                                        }
                                        if (env.BUILD_LITELLM == 'true') {
                                            env.LITELLM_REF = pushImage(env.LITELLM_IMAGE_REPO)
                                        }
                                        currentBuild.description = "${env.IMAGE_TAG} · ${builtImageNames()}"
                                    }
                                    sh 'docker logout "$REGISTRY"'
                                }
                            }
                        }
                    }
                    post { failure { recordFailedStage() } }
                }

                stage('Sync Infra') {
                    when { expression { anyImageToBuild() } }
                    steps {
                        script {
                            try {
                                syncInfraImage()
                            } catch (e) {
                                env.INFRA_SYNC_FAILED = 'true'
                                throw e
                            }
                        }
                    }
                    post { failure { recordFailedStage() } }
                }
            }
        }
    }

    post {
        always {
            archiveArtifacts artifacts: "${REPORT_DIR}/**", allowEmptyArchive: true
            // Jenkins 서버 디스크 정리 (빌드하지 않은 이미지는 없으므로 지우기 실패는 무시)
            sh '''
                if [ -n "$IMAGE_TAG" ]; then
                    docker image rm "$IMAGE_REPO:$IMAGE_TAG" "$LITELLM_IMAGE_REPO:$IMAGE_TAG" > /dev/null 2>&1 || true
                fi
            '''
        }
        // ── main: 결과마다 한 번 ──
        success {
            script {
                if (env.BRANCH_NAME == 'main') {
                    def result
                    if (!anyImageToBuild()) {
                        result = "이미지 변경 없음 (빌드·infra 갱신 건너뜀)"
                    } else if (env.INFRA_CHANGED == 'true') {
                        result = "infra 반영 (모니터링 VM은 `ansible-playbook playbooks/monitoring.yml` 실행 시 교체)\n${imageSummary()}"
                    } else {
                        result = "infra가 이미 같은 digest를 가리킴 (변경 없음)\n${imageSummary()}"
                    }
                    notifyMain('good', "✅ *main 성공* · ${result}")
                } else if (env.CHANGE_ID) {
                    // 직전 빌드가 실패였으면 "이전 실패 해결"을 붙인다 (fixed 알림을 따로 보내지 않고 여기서 함께 처리)
                    def fixed = currentBuild.previousBuild?.result in ['FAILURE', 'UNSTABLE']
                    slackSend(channel: env.SLACK_CHANNEL, color: 'good',
                              message: "✅ *${APP_NAME}* ${prLine()} 검사 통과${fixed ? ' (이전 실패 해결)' : ''} · ${buildLink()}")
                }
            }
        }
        failure {
            script {
                if (env.BRANCH_NAME == 'main' && env.INFRA_SYNC_FAILED == 'true') {
                    notifyMain('danger', "🔴 *main infra 갱신 실패* · 이미지는 push됨. `${env.INFRA_IMAGE_FILE}`을 직접 맞춰 주세요:\n" +
                        "`ai_analyzer_image: \"${env.AGENT_REF}\"`\n`ai_litellm_image: \"${env.LITELLM_REF}\"`")
                } else if (env.BRANCH_NAME == 'main') {
                    notifyMain('danger', "🔴 *main 실패* · infra의 이미지 값은 바뀌지 않음\n${failureDetail()}")
                } else if (env.CHANGE_ID) {
                    slackSend(channel: env.SLACK_CHANNEL, color: 'danger', message: "🔴 *${APP_NAME}* ${prLine()} 검사 실패\n${failureDetail()}")
                }
            }
        }
        aborted {
            script {
                if (env.BRANCH_NAME == 'main') {
                    notifyMain('#999999', "⚪ *main 중단* · infra는 바뀌지 않았을 수 있음 · ${buildLink('console', 'Console Output')}")
                }
            }
        }
        cleanup { cleanWs() }
    }
}

// ───────────────────────── helpers ─────────────────────────

// 이미지의 ENTRYPOINT(trivy, gitleaks 등)를 비우고 셸로 실행한다. HOME은 jenkins 사용자가 쓸 수 있는 곳으로 둔다.
// 외부 다운로드가 멈추지 않도록 MTU 1450 네트워크(CI_NETWORK, Prepare에서 생성)로 띄운다.
def inContainer(String image, String args = '', Closure body) {
    docker.image(image).inside("--entrypoint= -e HOME=/tmp --network ${env.CI_NETWORK} ${args}") { body() }
}

// 호스트 Docker 데몬을 쓰는 컨테이너 인자 (docker.sock 그룹 권한 포함)
def dockerSocketArgs() {
    def gid = sh(script: 'stat -c %g /var/run/docker.sock', returnStdout: true).trim()
    return "-v /var/run/docker.sock:/var/run/docker.sock --group-add ${gid}"
}

def withDocker(Closure body) {
    inContainer(env.DOCKER_IMAGE, dockerSocketArgs(), body)
}

// infra 레포를 얕게 받아 body에 폴더 경로를 넘긴다. body 안에서는 GIT_ASKPASS로 push도 할 수 있다.
// 토큰을 URL이나 .git/config에 남기지 않도록 askpass로 전달한다
def withInfraRepo(Closure body) {
    def infraDir = "${env.WORKSPACE}/.infra"
    withCredentials([usernamePassword(credentialsId: env.INFRA_CRED_ID, usernameVariable: 'GIT_USER', passwordVariable: 'GIT_TOKEN')]) {
        writeFile file: '.git-askpass.sh', text: '#!/bin/sh\ncase "$1" in Username*) echo "$GIT_USER" ;; *) echo "$GIT_TOKEN" ;; esac\n'
        withEnv(["GIT_ASKPASS=${env.WORKSPACE}/.git-askpass.sh", "GIT_TERMINAL_PROMPT=0", "INFRA_DIR=${infraDir}"]) {
            sh 'chmod 700 .git-askpass.sh && rm -rf "$INFRA_DIR" && git clone -q --depth 20 --branch "$INFRA_BRANCH" "$INFRA_REPO_URL" "$INFRA_DIR"'
            body(infraDir)
        }
    }
}

// INFRA_IMAGE_FILE에서 `ai_..._image: "<ref>"` 줄을 읽어 {키: ref}로 돌려준다
@NonCPS
def parseImageRefs(String text) {
    def refs = [:]
    text.eachLine { line ->
        def m = line =~ /^(ai_\w+_image):\s*"([^"]+)"\s*$/
        if (m.find()) {
            refs[m.group(1)] = m.group(2)
        }
    }
    return refs
}

// <repo>:<태그>@<digest>에서 태그(= 이미지를 빌드한 커밋 sha 7자리)를 꺼낸다. 모양이 다르면 빈 값
@NonCPS
def commitOfRef(String ref) {
    def m = ref =~ /:([0-9a-f]{7,40})@sha256:[0-9a-f]+$/
    return m.find() ? m.group(1) : ''
}

// 이미지 하나를 빌드할지 정한다. 기록된 커밋과 지금 커밋 사이에 paths가 바뀌었으면 빌드한다
def planImage(String label, String oldRef, String paths) {
    def plan
    if (!oldRef) {
        plan = [build: true, old: null, reason: 'infra에 값 없음 (첫 릴리스)']
    } else {
        def sha = commitOfRef(oldRef)
        def known = sha && sh(script: "git cat-file -e '${sha}^{commit}' 2>/dev/null", returnStatus: true) == 0
        if (!known) {
            plan = [build: true, old: oldRef, reason: "기록된 커밋 ${sha ?: '(태그 모양이 다름)'}을 찾을 수 없음"]
        } else if (sh(script: "git diff --quiet '${sha}' HEAD -- ${paths}", returnStatus: true) != 0) {
            plan = [build: true, old: oldRef, reason: "${sha} 이후 변경 있음"]
        } else {
            plan = [build: false, old: oldRef, reason: "${sha} 이후 변경 없음"]
        }
    }
    echo "${label} 이미지: ${plan.build ? '빌드' : '유지'} (${plan.reason})"
    return plan
}

def anyImageToBuild() {
    env.BUILD_AGENT == 'true' || env.BUILD_LITELLM == 'true'
}

// source 라벨: GHCR 패키지를 이 레포에 연결한다 (패키지 페이지·권한 상속)
def buildAndScan(String repo, String dockerfile, String reportName) {
    // 실패 알림에서 어느 이미지의 어느 단계(빌드/스캔)가 실패했는지 알 수 있게 남긴다
    env.CURRENT_IMAGE_FILE = dockerfile
    env.CURRENT_IMAGE_REPORT = reportName
    env.CURRENT_IMAGE_SCANNED = 'false'
    withEnv(["BUILD_REPO=${repo}", "BUILD_DOCKERFILE=${dockerfile}"]) {
        withDocker {
            sh '''
                docker build --pull --platform "$IMAGE_PLATFORM" -f "$BUILD_DOCKERFILE" \
                    --label org.opencontainers.image.source=https://github.com/pika-chew/DangUBI_AIOps \
                    --label org.opencontainers.image.revision="$GIT_COMMIT" \
                    -t "$BUILD_REPO:$IMAGE_TAG" .
            '''
        }
        env.CURRENT_IMAGE_SCANNED = 'true'
        inContainer(env.TRIVY_IMAGE, dockerSocketArgs()) {
            trivyScan(reportName, 'image --severity CRITICAL --ignore-unfixed "$BUILD_REPO:$IMAGE_TAG"')
        }
    }
}

// push하고 digest로 고정한 참조(<repo>:<태그>@<digest>)를 돌려준다. GHCR 태그는 덮어쓸 수 있으므로 배포는 digest로 한다
def pushImage(String repo) {
    def repoDigest
    withEnv(["PUSH_REPO=${repo}"]) {
        sh 'docker push "$PUSH_REPO:$IMAGE_TAG"'
        repoDigest = sh(script: 'docker inspect --format "{{index .RepoDigests 0}}" "$PUSH_REPO:$IMAGE_TAG"', returnStdout: true).trim()
    }
    return "${repo}:${env.IMAGE_TAG}@${repoDigest.substring(repoDigest.indexOf('@') + 1)}"
}

def builtImageNames() {
    def names = []
    if (env.BUILD_AGENT == 'true') { names << 'agent' }
    if (env.BUILD_LITELLM == 'true') { names << 'litellm' }
    return names.join(', ')
}

// Slack 알림용: 이미지마다 새로 반영했는지, 유지했는지
def imageSummary() {
    def line = { String label, String built, String ref, String reason ->
        def digest = ref?.contains('@') ? shortDigest(ref.substring(ref.indexOf('@') + 1)) : '-'
        built == 'true' ? "• ${label}: `${env.IMAGE_TAG}` · `${digest}` 새로 반영" : "• ${label}: 유지 (${reason})"
    }
    return [line('agent', env.BUILD_AGENT, env.AGENT_REF, env.AGENT_REASON),
            line('litellm', env.BUILD_LITELLM, env.LITELLM_REF, env.LITELLM_REASON)].join('\n')
}

// INFRA_IMAGE_FILE을 두 이미지 값으로 통째로 다시 쓰고 main에 push한다. 빌드하지 않은 이미지는 기존 값 그대로다.
// 파일이 없으면(첫 릴리스) 새로 만든다. 다른 파이프라인이 그사이 main에 push했다면 rebase 후 다시 시도한다.
def syncInfraImage() {
    withInfraRepo { infraDir ->
        writeFile file: "${infraDir}/${env.INFRA_IMAGE_FILE}", text: """\
---
# DangUBI_AIOps Jenkins가 main 빌드마다 다시 쓴다. 직접 고치지 않는다
# 태그(git sha 7자리)는 그 이미지를 빌드한 커밋이고, 실제로는 digest로 고정된 이미지를 받는다
# 바뀐 이미지만 새로 빌드하므로 두 이미지의 태그가 다를 수 있다
ai_analyzer_image: "${env.AGENT_REF}"
ai_litellm_image: "${env.LITELLM_REF}"
"""
        def changed = sh(script: 'cd "$INFRA_DIR" && git add "$INFRA_IMAGE_FILE" && ! git diff --cached --quiet', returnStatus: true) == 0
        env.INFRA_CHANGED = changed.toString()
        if (!changed) {
            echo "infra 레포가 이미 같은 이미지 값을 가리킵니다."
            return
        }
        withEnv(["BUILT_NAMES=${builtImageNames()}"]) {
            sh '''
                cd "$INFRA_DIR"
                git -c user.name="Jenkins" -c user.email="jenkins@dangubi.local" commit -q \
                    -m "chore: update aiops images (${BUILT_NAMES}) to ${IMAGE_TAG}" \
                    -m "Deployed by ${JOB_NAME} #${BUILD_NUMBER} from DangUBI_AIOps@${GIT_COMMIT}" \
                    -m "${BUILD_URL}"
                for attempt in 1 2 3; do
                    git push -q origin "HEAD:$INFRA_BRANCH" && exit 0
                    echo "push 실패 (${attempt}/3) → 최신 main으로 rebase 후 재시도"
                    git pull -q --rebase origin "$INFRA_BRANCH"
                done
                exit 1
            '''
        }
    }
}

// Trivy 결과를 콘솔과 리포트 파일에 같이 남긴다. 취약점이 있으면 리포트를 출력한 뒤 실패로 끝낸다.
// (--output을 쓰면 콘솔에는 아무것도 나오지 않으므로 파일을 다시 출력한다)
// 경로 변수 이름은 TRIVY_로 시작하면 안 된다. Trivy가 TRIVY_<플래그> 환경변수를 플래그 값으로 읽는다
def trivyScan(String reportName, String args) {
    withEnv(["SCAN_REPORT=${env.REPORT_DIR}/${reportName}"]) {
        sh """
            rc=0
            trivy ${args} --cache-dir .trivy-cache --exit-code 1 --output "\$SCAN_REPORT" || rc=\$?
            [ -f "\$SCAN_REPORT" ] && cat "\$SCAN_REPORT"
            exit \$rc
        """
    }
}

// 실패한 단계 이름을 남긴다. 가장 먼저 실패한 단계만 기록한다.
def recordFailedStage() {
    if (!env.FAILED_STAGE) {
        env.FAILED_STAGE = env.STAGE_NAME
    }
}

// 실패 알림에 붙일 내용: 실패한 단계, 단계별 원인을 볼 수 있는 곳(테스트 결과·스캔 리포트), 콘솔 로그 링크
def failureDetail() {
    def parts = []
    if (env.FAILED_STAGE) {
        parts << "*${env.FAILED_STAGE}* 단계에서 실패"
    }
    def detail = null
    switch (env.FAILED_STAGE) {
        case 'Test':
            if (env.TEST_FAIL_COUNT && env.TEST_FAIL_COUNT != '0') {
                detail = "테스트 ${env.TEST_FAIL_COUNT}개 실패 / 전체 ${env.TEST_TOTAL_COUNT}개 (${buildLink('testReport/', '테스트 결과')})"
            } else {
                detail = "테스트 결과 없음 (패키지 설치 실패, import 오류 등)"
            }
            break
        case 'Secret Scan':
            detail = reportLink('gitleaks.json', '비밀값이 커밋에 포함됨')
            break
        case 'SCA':
            detail = reportLink('trivy-sca.txt', '파이썬 패키지 취약점(HIGH/CRITICAL) 발견')
            break
        case 'Image Build & Scan':
            // 마지막으로 다루던 이미지가 실패한 것이다 (앞 이미지는 통과했으므로 다음으로 넘어왔다)
            detail = env.CURRENT_IMAGE_SCANNED == 'true'
                ? reportLink(env.CURRENT_IMAGE_REPORT, "${env.CURRENT_IMAGE_FILE} 이미지 취약점(CRITICAL) 발견")
                : "${env.CURRENT_IMAGE_FILE ?: 'Dockerfile'} docker build 실패 (Console Output 확인)"
            break
        case 'Plan Images':
            detail = 'infra 레포 읽기 또는 변경 비교 실패 (Console Output 확인)'
            break
    }
    if (detail) {
        parts << detail
    }
    parts << buildLink('console', 'Console Output')
    return parts.join(' · ')
}

// 리포트 파일이 있을 때만 설명과 링크를 만든다 (스캔 전에 실패했으면 파일이 없다)
def reportLink(String reportName, String label) {
    fileExists("${env.REPORT_DIR}/${reportName}") ? "${label} (${buildLink("artifact/${env.REPORT_DIR}/${reportName}", reportName)})" : null
}

// main 결과 알림. 어떤 커밋의 어느 빌드인지를 함께 붙인다.
def notifyMain(String color, String message) {
    slackSend(channel: env.SLACK_CHANNEL, color: color,
              message: "*${env.APP_NAME}* ${message}\n${commitLine()} · ${buildLink()}")
}

// Slack 링크. path가 없으면 빌드 페이지, 있으면 빌드 아래의 하위 경로(console, artifact/...)
def buildLink(String path = '', String label = null) {
    "<${env.BUILD_URL}${path}|${label ?: "#${env.BUILD_NUMBER}"}>"
}

// Prepare 전에 실패하면 커밋 정보가 없으므로 브랜치 이름으로 대신 표시
def commitLine() {
    env.COMMIT_SUBJECT
        ? "`${env.GIT_COMMIT.take(7)}` ${slackEscape(env.COMMIT_SUBJECT)} (${slackEscape(env.COMMIT_AUTHOR)})"
        : "`${env.BRANCH_NAME}`"
}

def prLine() {
    "<${env.CHANGE_URL}|PR #${env.CHANGE_ID}> ${slackEscape(env.CHANGE_TITLE)} (${slackEscape(env.CHANGE_AUTHOR)})"
}

// sha256:<64자> → sha256:<앞 12자>
def shortDigest(String digest) {
    digest = digest ?: '-'
    digest.length() > 19 ? digest.take(19) : digest
}

// Slack mrkdwn에서 특수 의미가 있는 문자를 바꾼다
def slackEscape(String text) {
    (text ?: '').replace('&', '&amp;').replace('<', '&lt;').replace('>', '&gt;')
}
