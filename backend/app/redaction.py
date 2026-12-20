"""Pseudonymize sensitive evidence before persistence or template mining."""
import hmac
import ipaddress
import logging
import re
import secrets
from functools import lru_cache

from app.config import get_settings


@lru_cache(maxsize=1)
def development_key():
    logging.getLogger(__name__).warning(
        "REDACTION_SALT unset, using a random process-local key. Tokens will change on restart."
    )
    return secrets.token_bytes(32)


def redaction_key(settings):
    salt = settings.redaction_salt.get_secret_value()
    if salt.strip():
        return salt.encode()
    if settings.environment.strip().casefold() == "production":
        raise RuntimeError("REDACTION_SALT is required in production")
    return development_key()


def token(kind, value, key):
    digest = hmac.digest(key, f"{kind}:{value}".encode(), "sha256").hex()
    return f"<{kind}:{digest[:16]}>"


def luhn(digits):
    total = 0
    for i, digit in enumerate(reversed(digits)):
        n = int(digit) * (2 if i % 2 else 1)
        total += n - 9 if n > 9 else n
    return total % 10 == 0


def card_number(digits):
    size = len(digits)
    supported = (
        (size in (13, 16, 19) and digits.startswith("4"))
        or (size == 16 and ("51" <= digits[:2] <= "55" or "2221" <= digits[:4] <= "2720"))
        or (size == 15 and digits.startswith(("34", "37")))
        or (16 <= size <= 19 and (digits.startswith(("6011", "65")) or "644" <= digits[:3] <= "649"))
    )
    return supported and luhn(digits)


# Bound candidates before parsing addresses. IPv6 requires at least two colons.
SENSITIVE = re.compile(r"""
    (?P<existing><(?:ip|mac|jwt|aws|api|email|card):[a-f0-9]{16}>)
  | (?P<jwt>\beyJ[\w-]+\.[\w-]+\.[\w-]+)
  | (?P<aws>\b(?:AKIA|ASIA)[A-Z0-9]{16}\b)
  | (?P<api>\b(?:sk-|gh[pousr]_|github_pat_|xox[a-z]-)[A-Za-z0-9_-]{8,})
  | (?P<email>(?<![\w.+-])[\w.+-]+@[\w.-]+\.[A-Za-z]{2,}\b)
  | (?P<mac>(?i:\b(?:[a-f0-9]{4}\.){2}[a-f0-9]{4}\b|
                \b(?:[a-f0-9]{2}:){5}[a-f0-9]{2}\b(?!:)|
                \b(?:[a-f0-9]{2}-){5}[a-f0-9]{2}\b))
  | (?P<ipv6>(?i:\[[a-f0-9:.]{2,45}\](?::[0-9]{1,5})?|
      (?<!\w)(?=[a-f0-9]{0,4}:[a-f0-9]{0,4}:)[a-f0-9:.]{2,45}(?![\w:])))
  | (?P<ipv4>(?<![\w.])(?:[0-9]{1,3}\.){3}[0-9]{1,3}(?::[0-9]{1,5})?(?!\w|-[a-zA-Z]|\.\d))
  | (?P<card>(?<!blk_-)\b(?:[0-9]{4}(?:[ -][0-9]{4}){2}[ -][0-9]{1,4}(?:[ -][0-9]{1,3})?|
                 [0-9]{4}[ -][0-9]{6}[ -][0-9]{5}|[0-9]{13,19})\b)
""", re.X)


def redact(value, *, key=None):
    if key is None:
        key = redaction_key(get_settings())

    def replace(match):
        kind, raw = match.lastgroup, match.group()
        if kind == "existing":
            return raw
        if kind == "card":
            digits = raw.replace(" ", "").replace("-", "")
            if not card_number(digits):
                return raw
            raw = digits
        if kind in ("ipv4", "ipv6"):
            ip = raw.partition(":")[0] if kind == "ipv4" else raw.split("]")[0].lstrip("[").rstrip(".")
            try:
                address = ipaddress.ip_address(ip)
            except ValueError:
                return raw
            has_port = ":" in raw if kind == "ipv4" else "]:" in raw
            suffix = ":<port>" if has_port else "." if raw.endswith(".") else ""
            return token("ip", address.compressed, key) + suffix
        if kind == "mac":
            raw = re.sub(r"[:.-]", "", raw.lower())
        return token(kind, raw, key)

    value = re.sub(r"(https?://)[^/@\s]+:[^/@\s]+@", r"\1[REDACTED]@", value)
    # Preserve correlation for recognized credentials, even in headers or key/value pairs.
    def credential(match):
        prefix, secret = match.groups()
        secret = secret.strip("\"'")
        known = SENSITIVE.fullmatch(secret)
        if known and known.lastgroup in {"jwt", "api", "aws"}:
            return prefix + replace(known)
        if re.fullmatch(r"<(?:jwt|api|aws):[a-f0-9]{16}>", secret):
            return prefix + secret
        return prefix + "[REDACTED]"

    value = re.sub(r"(?i)(bearer\s+)([^\s,;]+)", credential, value)
    value = re.sub(r"""(?ix)(["']?(?:password|passwd|token|secret|authorization|api[_-]?key)["']?\s*[:=]\s*(?:bearer\s+)?)("[^"\n]*"|'[^'\n]*'|[^\s,;]+)""", credential, value)
    return SENSITIVE.sub(replace, value)
