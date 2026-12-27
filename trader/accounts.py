"""Account formats supported by both credential bootstrap and broker observation."""
import re

_PREFIX = {"paper": "DUR?", "live": "U"}
_DIGITS = r"[0-9]{5,12}"
_ACCOUNT = re.compile("(?:" + "|".join(_PREFIX.values()) + ")" + _DIGITS)


def valid_account(account: str, profile: str) -> bool:
    return profile in _PREFIX and bool(re.fullmatch(_PREFIX[profile] + _DIGITS, account))


def redact_accounts(text: str) -> str:
    return _ACCOUNT.sub("••••", text)
