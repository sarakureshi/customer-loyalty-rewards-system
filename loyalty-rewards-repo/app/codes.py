"""Code generation and verification.

Format: 11 random chars + 1 check char, shown as XXXX-XXXX-XXXX.
Only HMAC(secret, code) is stored.
"""
import hashlib
import hmac
import secrets

ALPHABET = "ABCDEFGHJKMNPQRSTUVWXYZ23456789"  # 31 chars: no 0 O 1 I L
assert len(ALPHABET) == 31 and not set("01OIL") & set(ALPHABET)


def _check_char(body: str) -> str:
    # Weighted sum mod 31: catches single-char typos and most swaps.
    total = sum((i + 1) * ALPHABET.index(c) for i, c in enumerate(body))
    return ALPHABET[total % 31]


def generate_code() -> str:
    body = "".join(secrets.choice(ALPHABET) for _ in range(11))
    return body + _check_char(body)


def normalise(raw: str) -> str:
    return "".join(ch for ch in (raw or "").upper() if ch.isalnum())


def is_well_formed(raw: str) -> bool:
    code = normalise(raw)
    if len(code) != 12 or any(c not in ALPHABET for c in code):
        return False
    return code[-1] == _check_char(code[:-1])


def pretty(code: str) -> str:
    return f"{code[0:4]}-{code[4:8]}-{code[8:12]}"


def hash_code(raw: str, secret: str) -> str:
    return hmac.new(secret.encode(), normalise(raw).encode(), hashlib.sha256).hexdigest()
