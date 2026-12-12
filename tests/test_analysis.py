import json

import pytest

from app.analysis import MAX_CAUSE_CHARS, MAX_COMMANDS, MAX_EVIDENCE, is_read_only, parse_analysis


def answer(**overrides):
    data = {
        "cause": "os-cmp1 메모리 누수 가능성",
        "confidence": "보통",
        "evidence": ["메모리 72% → 94%"],
        "commands": [{"description": "메모리 상위 프로세스", "command": "ps aux --sort=-%mem | head"}],
        "missing": [],
    }
    data.update(overrides)
    return json.dumps(data, ensure_ascii=False)


# ---------- JSON 형식 ----------


def test_valid_answer_is_parsed():
    result = parse_analysis(answer())

    assert result.error is None
    assert result.analysis.cause == "os-cmp1 메모리 누수 가능성"
    assert result.analysis.confidence == "보통"
    assert result.analysis.commands[0].command == "ps aux --sort=-%mem | head"
    assert result.blocked_commands == []


def test_code_fence_and_extra_text_are_tolerated():
    text = "분석 결과입니다.\n```json\n" + answer() + "\n```\n참고하세요."

    assert parse_analysis(text).analysis is not None


@pytest.mark.parametrize("text", ["", "원인은 메모리입니다.", "{broken json", "[1, 2]"])
def test_non_json_is_format_error(text):
    result = parse_analysis(text)

    assert result.analysis is None
    assert result.error.startswith("응답 형식 오류")


@pytest.mark.parametrize(
    ("text", "detail"),
    [
        ("원인은 메모리입니다.", "중괄호 없음"),
        ("{broken json", "중괄호 없음"),
        # 명령어 안의 \| 를 JSON 이스케이프(\\|) 없이 쓴 경우. 위치는 앞 문장을 포함한 원문 기준이다
        ('답입니다 {"command": "grep a\\|b"}', "Invalid \\escape (원문 위치 24)"),
        ("{}", None),  # JSON은 맞고 필드 검사에서 떨어진 경우
    ],
    ids=["no-brace", "no-closing-brace", "bad-escape", "schema"],
)
def test_json_failure_detail(text, detail):
    result = parse_analysis(text)

    assert result.detail == detail


def test_wrong_confidence_is_format_error():
    result = parse_analysis(answer(confidence="매우 높음"))

    assert result.analysis is None
    assert "confidence" in result.error


def test_missing_cause_is_format_error():
    data = json.loads(answer())
    del data["cause"]

    assert "cause" in parse_analysis(json.dumps(data)).error


def test_long_values_are_cut_not_failed():
    result = parse_analysis(answer(cause="가" * 500, evidence=["근거"] * 10))

    assert len(result.analysis.cause) == MAX_CAUSE_CHARS
    assert len(result.analysis.evidence) == MAX_EVIDENCE


def test_optional_lists_default_to_empty():
    data = json.loads(answer())
    del data["commands"], data["missing"], data["evidence"]

    analysis = parse_analysis(json.dumps(data)).analysis

    assert (analysis.commands, analysis.missing, analysis.evidence) == ([], [], [])


# ---------- 명령어 걸러내기 ----------


def test_dangerous_commands_are_removed_and_reported():
    commands = [
        {"description": "파드 목록", "command": "kubectl get pods -n app"},
        {"description": "재시작", "command": "kubectl rollout restart deploy/api -n app"},
        {"description": "로그", "command": "kubectl logs deploy/api -n app --since=10m"},
    ]

    result = parse_analysis(answer(commands=commands))

    assert [c.command for c in result.analysis.commands] == [
        "kubectl get pods -n app",
        "kubectl logs deploy/api -n app --since=10m",
    ]
    assert result.blocked_commands == ["kubectl rollout restart deploy/api -n app"]


def test_commands_are_limited():
    commands = [{"description": f"조회 {i}", "command": f"kubectl get pods -n ns{i}"} for i in range(6)]

    assert len(parse_analysis(answer(commands=commands)).analysis.commands) == MAX_COMMANDS


@pytest.mark.parametrize(
    "command",
    [
        "kubectl get pods -n app -o wide",
        "kubectl describe node k8s-w1",
        "kubectl logs api-7d9f -c api --since=10m",
        "kubectl top pod -n app",
        "kubectl get events -n app --sort-by=.lastTimestamp",
        "systemctl status nova-compute",
        'journalctl -u docker --since "10 min ago" | grep -i error',
        "df -h && free -m",
        "ps aux --sort=-%mem | head -20",
        "docker ps -a",
        "docker logs --tail 100 loki 2>&1",
        "docker stats --no-stream",
        "openstack server list --all-projects",
        "openstack server show os-vm-1",
        "aws logs describe-log-groups --region ap-northeast-2",
        "aws sqs get-queue-attributes --queue-url https://example/q --attribute-names All",
        "helm list -A",
        "terraform plan",
        "curl -s http://prometheus:9090/api/v1/alerts",
        'sum by (instance) (rate(node_cpu_seconds_total{mode!="idle"}[5m])) > 0.9',
        '{namespace="app", pod=~"api-.*"} |= "error" | json | latency > 1s',
        "find /var/log -name '*.log' -mtime -1",
    ],
)
def test_read_only_commands_are_allowed(command):
    assert is_read_only(command)


@pytest.mark.parametrize(
    "command",
    [
        "kubectl delete pod api-7d9f",
        "kubectl -n app delete pod api-7d9f",  # 옵션이 하위 명령 앞에 와도
        "kubectl scale deploy/api --replicas=0",
        "kubectl exec -it api-7d9f -- sh",
        "kubectl apply -f fix.yaml",
        "/usr/local/bin/kubectl cordon k8s-w1",
        "systemctl restart nova-compute",
        "sudo systemctl status nova-compute",
        "docker restart loki",
        "docker compose down",
        "docker compose -f /opt/monitoring/docker-compose.yml up -d",
        "openstack server reboot os-vm-1",
        "openstack server delete os-vm-1",
        "aws ec2 terminate-instances --instance-ids i-123",
        "aws s3 rm s3://bucket/key",
        "aws lambda invoke --function-name f out.json",
        "terraform apply -auto-approve",
        "helm upgrade api ./chart",
        "rm -rf /var/lib/monitoring",
        "kill -9 1234",
        "df -h; reboot",
        "kubectl get pods && kubectl delete pod x",
        "kubectl get pods | xargs kubectl delete pod",
        "ps aux | xargs -n1 kill",
        "echo $(rm -rf /tmp/x)",
        "echo `reboot`",
        "kubectl get pods > /tmp/pods.txt",
        "journalctl -u x >> out.log",
        "kubectl get pods | tee pods.txt",
        "curl -X POST http://alertmanager:9093/api/v2/silences",
        "curl -d '{}' http://x",
        "curl --data-binary @f http://x",
        "sed -i 's/a/b/' /etc/hosts",
        "find /var/log -name '*.gz' -delete",
        "find / -name x -exec rm {} \\;",
        "ansible-playbook playbooks/monitoring.yml",
        "env FOO=1 rm -rf /",
    ],
)
def test_state_changing_commands_are_blocked(command):
    assert not is_read_only(command)


def test_overlong_command_is_blocked():
    long_command = "kubectl get pods " + "-l a=b " * 100

    result = parse_analysis(answer(commands=[{"description": "긴 명령", "command": long_command}]))

    assert result.analysis.commands == []
    assert len(result.blocked_commands) == 1
