"""Secrets for the single-customer systemd service. Never persist provider responses."""

import os
import re
import stat
import time
from dataclasses import dataclass, field
from decimal import Decimal
from pathlib import Path
from typing import Literal

from mail_queue import Retry
from monitor import request

CONFIG_ERROR = "Проверьте учётные данные службы и права доступа к ним."
POLICY_ERROR = "ИИ приостановлен. Проверьте доступ к OpenRouter, тип ключа, лимит и остаток."


def credential(
    name: Literal[
        "supplier", "gmail-password", "openrouter", "agent", "catalog-url", "catalog-token"
    ],
) -> str:
    location = os.environ.get("CREDENTIALS_DIRECTORY")
    if not location or not Path(location).is_absolute():
        raise SystemExit(CONFIG_ERROR)
    try:
        # Inspect the opened file and bound the read, including for bad configurations.
        flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
        fd = os.open(Path(location) / name, flags)
        try:
            meta = os.fstat(fd)
            if not stat.S_ISREG(meta.st_mode) or (os.name == "posix" and meta.st_mode & 0o077):
                raise SystemExit(CONFIG_ERROR)
            data = os.read(fd, 513)
        finally:
            os.close(fd)
        text = data.decode("utf-8").removesuffix("\n").removesuffix("\r")
    except (OSError, UnicodeError):
        raise SystemExit(CONFIG_ERROR) from None
    if len(data) > 512 or not text.isprintable() or not text.strip():
        raise SystemExit(CONFIG_ERROR)
    return text.strip()


def allowed(info: dict) -> bool:
    # Management and inference keys have the same prefix. Require an explicit verdict.
    if (
        info.get("is_management_key") is not False
        or info.get("is_provisioning_key", False) is not False
    ):
        return False

    def number(value) -> Decimal:
        if isinstance(value, bool) or not isinstance(value, (int, float, Decimal)):
            return Decimal(0)
        parsed = Decimal(value)
        return parsed if parsed.is_finite() else Decimal(0)

    return 0 < number(info.get("limit_remaining")) <= number(info.get("limit"))


@dataclass(slots=True)
class ServiceKey:
    _value: str = field(repr=False)
    _until: float = field(default=0, init=False, repr=False)

    def __post_init__(self):
        if not re.fullmatch(r"sk-or-[A-Za-z0-9_-]{20,}", self._value):
            raise SystemExit(CONFIG_ERROR)

    def authorization(self) -> str:
        # The provider enforces the actual budget. Cache only a positive decision.
        now = time.monotonic()
        if now >= self._until:
            try:
                info = request(
                    "https://openrouter.ai/api/v1/key", token=self._value, timeout_seconds=10
                )["data"]
                approved = allowed(info)
            except Exception:
                raise Retry(POLICY_ERROR, provider=True) from None
            if not approved:
                raise Retry(POLICY_ERROR, provider=True)
            self._until = now + 300
        return f"Bearer {self._value}"
