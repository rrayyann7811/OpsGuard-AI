import hmac
import re
from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient

from app.config import Settings
from app.grouping import mask
from app.hosted import HostedSettings, create_app
from app.incidents import redact
from app.main import app
from app.redaction import development_key, redaction_key


@pytest.mark.parametrize("kind,raw", [
    ("ip", "192.0.2.123:443"), ("ip", "2001:db8::3"), ("ip", "[2001:db8::2]:8080"),
    ("ip", "::ffff:192.0.2.1"), ("ip", "::1"), ("mac", "aa:BB:cc:11:22:33"),
    ("mac", "00-11-22-33-44-55"), ("mac", "0011.2233.4455"),
    ("jwt", "eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxMjMifQ.testSignature"),
    ("aws", "AKIA" + "IOSFODNN7EXAMPLE"), ("api", "sk-proj-" + "x" * 32),
    ("api", "ghp_" + "x" * 36), ("api", "xoxb-" + "1234567890-1234567890-sample"),
    ("email", "alice+logs@example.co.uk"), ("card", "4111 1111 1111 1111"),
    ("card", "3782-822463-10005"), ("card", "4111111111111111"),
])
def test_sensitive_values(kind, raw):
    result = redact(f"found {raw}, retry")
    assert re.fullmatch(rf"found <{kind}:[0-9a-f]{{16}}>(?::<port>)?, retry", result)
    assert redact(result) == result


@pytest.mark.parametrize("value", [
    "1.2.3.4-beta", "12:34:56", "com.example.Foo$Bar", "org.apache.hadoop.mapreduce.Job",
    "order 4111111111111112", "order 4111-1111-1111-1112", "999.0.0.1",
    "metrics 1234567890123 1 2 3",
])
def test_false_positives(value):
    assert redact(value) == value


def test_stable_hmac_and_grouping():
    ip = "192.0.2.7"
    key = redaction_key(Settings(environment="production", redaction_salt="one"))
    expected = hmac.digest(key, f"ip:{ip}".encode(), "sha256").hex()[:16]
    assert redact(ip, key=key) == f"<ip:{expected}>"
    assert redact(ip + ":80", key=key) == redact(ip, key=key) + ":<port>"
    assert redact(ip, key=key) != redact(ip, key=b"two")
    assert mask("<ip:3fa2c1>") == mask(redact(ip)) == "<ip>"
    assert mask(redact(ip + ":80")) == mask("localhost:443")
    assert mask(redact("blk_-4111111111111111")) == "<blk>"


def test_keyed_credentials():
    secret = "ghp_" + "z" * 36
    for prefix in ("Bearer ", "Authorization: Bearer ", "token="):
        result = redact(prefix + secret)
        assert result == prefix + redact(secret)
        assert redact(result) == result


def test_production_requires_salt():
    with patch("app.main.settings", Settings(environment="production", redaction_salt=" ")):
        with pytest.raises(RuntimeError, match="REDACTION_SALT"), TestClient(app):
            pass
    with pytest.raises(RuntimeError, match="REDACTION_SALT"):
        create_app(HostedSettings(environment="production", redaction_salt=""))


def test_development_warning(caplog):
    development_key.cache_clear()
    settings = Settings(environment="development", redaction_salt="")
    assert redaction_key(settings) == redaction_key(settings)
    assert caplog.text.count("REDACTION_SALT") == 1


def test_long_ipv6_and_numeric_digest():
    assert re.fullmatch(r"<ip:[0-9a-f]{16}>", redact("ab:cd:ef:12:34:56:78:90"))
    assert redact("<ip:4111111111111111>") == "<ip:4111111111111111>"


@pytest.mark.parametrize("value", [
    "1734672000000", "1734672000000000001", "blk_4111111111111111", "blk_-4111111111111111",
])
def test_non_card_identifiers(value):
    assert redact(value) == value


@pytest.mark.parametrize("prefix,size,valid", [
    ("4", 13, True), ("4", 19, True), ("4", 15, False),
    ("51", 16, True), ("55", 16, True), ("56", 16, False),
    ("2220", 16, False), ("2221", 16, True), ("2720", 16, True), ("2721", 16, False),
    ("34", 15, True), ("37", 16, False), ("6011", 19, True),
    ("643", 16, False), ("644", 17, True), ("649", 18, True), ("65", 16, True),
])
def test_card_ranges(prefix, size, valid):
    from app.redaction import luhn
    stem = prefix.ljust(size - 1, "0")
    number = next(stem + d for d in "0123456789" if luhn(stem + d))
    assert redact(number).startswith("<card:") is valid
