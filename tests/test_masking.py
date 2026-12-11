from pathlib import Path

import pytest

from app.masking import Masker, MaskingConfigError, get_masker

REPO_RULES = Path(__file__).resolve().parent.parent / "config" / "masking.yaml"

# 가짜 토큰은 문자열을 이어 붙여 만든다. 그대로 쓰면 CI의 Gitleaks가 진짜 시크릿으로 오인한다
FAKE_AWS_KEY = "AKIA" + "Z" * 16
FAKE_SLACK = "xox" + "b-" + "1234567890-abcdefghij"
FAKE_GITHUB = "gh" + "p_" + "a" * 36
FAKE_JWT = "eyJ" + "hbGciOiJIUzI1NiJ9" + ".eyJ" + "zdWIiOiIxIn0" + ".sig" + "nature_x"


@pytest.fixture(scope="module")
def masker():
    return Masker.from_file(REPO_RULES)


def mask(masker, text):
    return masker.mask(text)[0]


# ---------- 가려야 하는 것 ----------


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        (f"key={FAKE_AWS_KEY} used", "key=[TOKEN] used"),
        (f"slack {FAKE_SLACK}", "slack [TOKEN]"),
        (f"clone with {FAKE_GITHUB}", "clone with [TOKEN]"),
        (f"jwt {FAKE_JWT} end", "jwt [TOKEN] end"),
        ("Authorization: Bearer abcdefgh12345678", "Authorization: Bearer [TOKEN]"),
    ],
    ids=["aws", "slack", "github", "jwt", "bearer"],
)
def test_token_shapes_are_masked(masker, text, expected):
    assert mask(masker, text) == expected


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("login password=hunter2 ok", "login password=[SECRET] ok"),
        ('{"db_password": "p@ss w0rd"}', '{"db_password": "[SECRET]"}'),
        ("pwd='a b c' next", "pwd='[SECRET]' next"),
        ('{"access_token":"abc.def"}', '{"access_token":"[SECRET]"}'),
        ("client_secret: s3cr3t", "client_secret: [SECRET]"),
        ("API_KEY=xyz&next=1", "API_KEY=[SECRET]&next=1"),
    ],
    ids=["password", "json-key", "single-quoted", "access_token", "client_secret", "api_key"],
)
def test_secret_values_are_masked_by_key_name(masker, text, expected):
    assert mask(masker, text) == expected


def test_token_already_masked_is_not_masked_again(masker):
    assert mask(masker, f'"token":"{FAKE_SLACK}"') == '"token":"[TOKEN]"'


@pytest.mark.parametrize(
    "text",
    ["call 01012345678 now", "call 010-1234-5678 now", "call 011-123-4567 now"],
)
def test_phone_numbers_are_masked(masker, text):
    assert mask(masker, text) == "call [PHONE] now"


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("login failed for admin@example.com", "login failed for [EMAIL]"),
        ('{"email":"first.last+tag@mail.co.kr"}', '{"email":"[EMAIL]"}'),
        ("mail to a@b.io, c@d.io", "mail to [EMAIL], [EMAIL]"),
    ],
    ids=["plain", "json-subdomain", "two"],
)
def test_emails_are_masked(masker, text, expected):
    assert mask(masker, text) == expected


def test_lambda_message_is_masked(masker):
    # Lambda가 다루는 실제 메시지 모양 (DangUBI_Lambda/lambda-python/run_local.py)
    line = '{"vehicleId":"vehicle-001","ts":1793575800100,"ty":4,"pld":{"tid":354,"lat":37.509141,"lon":127.063228,"sp":70}}'

    masked, counts = masker.mask(line)

    assert masked == (
        '{"vehicleId":"[VEHICLE_ID]","ts":1793575800100,"ty":4,"pld":{"tid":354,"lat":[COORD],"lon":[COORD],"sp":70}}'
    )
    assert counts == {"vehicle_id": 1, "coordinate": 2}


PSEUDONYM_VIN = "FakeVehicle/Id+0000000000000000000000000000="


def test_pseudonym_vin_with_key_is_masked(masker):
    masked, counts = masker.mask(f'{{"vehicleId":"{PSEUDONYM_VIN}","ty":4}}')

    assert masked == '{"vehicleId":"[VEHICLE_ID]","ty":4}'
    assert counts == {"vehicle_id": 1}


def test_pseudonym_vin_without_key_is_masked(masker):
    masked, counts = masker.mask(f"processing {PSEUDONYM_VIN} failed, retry {PSEUDONYM_VIN}")

    assert masked == "processing [VEHICLE_ID] failed, retry [VEHICLE_ID]"
    assert counts == {"pseudonym_id": 2}


@pytest.mark.parametrize(
    "text",
    [
        PSEUDONYM_VIN[:-1] + "==",  # 44자지만 끝이 ==면 다른 길이의 데이터
        "x" + PSEUDONYM_VIN,  # 더 긴 문자열의 일부
        "a" * 64,  # idempotencyKey 같은 16진수 64자 해시
    ],
    ids=["double-padding", "longer-string", "hex-64"],
)
def test_other_hash_shapes_are_kept(masker, text):
    assert mask(masker, text) == text


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("vehicle_id=car-9 failed", "vehicle_id=[VEHICLE_ID] failed"),
        ("latitude: -33.8688, longitude: 151.2093", "latitude: [COORD], longitude: [COORD]"),
        ("gps 37.509141, 127.063228 lost", "gps [COORD] lost"),
    ],
    ids=["vehicle_id", "lat-long-words", "bare-pair"],
)
def test_vehicle_and_location_variants(masker, text, expected):
    assert mask(masker, text) == expected


# ---------- 가리면 안 되는 것 (분석에 필요) ----------


@pytest.mark.parametrize(
    "text",
    [
        "dial tcp 172.16.20.20:9090: connection refused",
        "pod api-7d9f-x2k node k8s-w1 OOMKilled",
        "ts=1793575800100 took 0.1234s",  # 타임스탬프 속 "01..."은 전화번호가 아니다
        "version 1.2345, ratio 0.5",
        "max_tokens=1500 tokens_used=57",  # token이 이름 일부일 뿐 비밀 값이 아니다
        "relatively slow, long running",  # lat·lon이 단어 속에 있어도 건드리지 않는다
        "image python@sha256:abc123 on user@host",  # 도메인 끝(.com 등)이 없으면 이메일이 아니다
        # 실제로 겪은 버그: 메트릭 흐름(소수점 4자리)이 좌표 쌍으로 가려졌다
        "흐름(오래된 → 최근): 28.4512, 28.4987, 28.5123, 28.6123",
    ],
)
def test_useful_values_are_kept(masker, text):
    masked, counts = masker.mask(text)

    assert masked == text
    assert counts == {}


def test_counts_are_per_rule(masker):
    _, counts = masker.mask("01012345678 and 01098765432, password=x")

    assert counts == {"phone": 2, "secret_value": 1}


# ---------- 규칙 파일 오류는 시작 때 드러나야 한다 ----------


def write_rules(tmp_path, text):
    path = tmp_path / "masking.yaml"
    path.write_text(text, encoding="utf-8")
    return path


def test_missing_file_is_error(tmp_path):
    with pytest.raises(MaskingConfigError):
        Masker.from_file(tmp_path / "none.yaml")


def test_empty_rules_is_error(tmp_path):
    with pytest.raises(MaskingConfigError, match="규칙"):
        Masker.from_file(write_rules(tmp_path, "rules: []\n"))


def test_invalid_regex_is_error(tmp_path):
    path = write_rules(tmp_path, "rules:\n  - {name: bad, pattern: '(unclosed', replacement: x}\n")

    with pytest.raises(MaskingConfigError, match="bad"):
        Masker.from_file(path)


def test_missing_group_reference_is_error(tmp_path):
    path = write_rules(tmp_path, "rules:\n  - {name: ref, pattern: 'abc', replacement: '\\g<1>x'}\n")

    with pytest.raises(MaskingConfigError, match="괄호"):
        Masker.from_file(path)


def test_repo_rules_load_through_settings(required_env):
    assert len(get_masker().rules) >= 1
