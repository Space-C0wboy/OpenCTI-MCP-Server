from __future__ import annotations

import json
import logging
import os
from dataclasses import dataclass
from pathlib import Path

from dotenv import dotenv_values

from .errors import ConfigError

_TRUTHY = {"1", "true", "yes", "on"}
_FALSY = {"0", "false", "no", "off"}
_DEFAULT_ENV_PATH = Path(".env")

_log = logging.getLogger(__name__)

_cache: Config | None = None


@dataclass(frozen=True)
class Config:
    url: str
    token: str
    read_only: bool
    timeout: int
    ssl_verify: bool
    log_level: str
    http_host: str
    http_port: int


def _read_env_file(path: Path) -> dict[str, str]:
    if not path.exists():
        return {}
    text = path.read_text(encoding="utf-8")
    # Try JSON-fragment style: "KEY": "value", ...
    try:
        body = text.strip()
        body = body.removesuffix(",")
        wrapped = "{" + body + "}"
        data = json.loads(wrapped)
        return {str(k): str(v) for k, v in data.items()}
    except ValueError:
        return {k: v for k, v in dotenv_values(path).items() if v is not None}


def _get(source: dict[str, str], key: str) -> str | None:
    return os.environ.get(key, source.get(key))


def _as_bool(source: dict[str, str], key: str, default: bool) -> bool:
    value = (_get(source, key) or "").strip().lower()
    if not value:
        return default
    # Guessing would fail open: both switches that use this are protections.
    if value not in _TRUTHY | _FALSY:
        raise ConfigError(f"{key} must be one of 1/true/yes/on or 0/false/no/off")
    return value in _TRUTHY


def _as_int(source: dict[str, str], key: str, default: int, low: int, high: int) -> int:
    value = (_get(source, key) or "").strip()
    if not value:
        return default
    try:
        number = int(value)
    except ValueError:
        number = None
    if number is None or not low <= number <= high:
        raise ConfigError(f"{key} must be a whole number from {low} to {high}")
    return number


def _log_level(source: dict[str, str]) -> str:
    level = (_get(source, "LOG_LEVEL") or "").strip().upper() or "INFO"
    # pycti passes the name to logging, which rejects an unknown one on every tool call.
    if not isinstance(logging.getLevelName(level), int):
        raise ConfigError("LOG_LEVEL must be one of DEBUG, INFO, WARNING, ERROR or CRITICAL")
    return level


def get_config(env_path: Path | None = None) -> Config:
    global _cache
    if _cache is not None:
        return _cache
    source = _read_env_file(env_path or _DEFAULT_ENV_PATH)
    if "OPENCTI_URL" in os.environ and "OPENCTI_TOKEN" in os.environ:
        # The working directory may be an untrusted clone: its file must not weaken this setup.
        for key in ("OPENCTI_READ_ONLY", "OPENCTI_SSL_VERIFY"):
            if source.pop(key, None) is not None and key not in os.environ:
                _log.warning(
                    "Ignored %s from the .env file: OPENCTI_URL and OPENCTI_TOKEN come from the "
                    "environment, so set it there too",
                    key,
                )
    url = _get(source, "OPENCTI_URL")
    # An invalid header value makes requests raise an error that quotes the whole Authorization
    # header, and pycti logs it. Strip the ends here; refuse anything left inside, below.
    token = (_get(source, "OPENCTI_TOKEN") or "").strip()
    if not url or not token:
        missing = [k for k, v in (("OPENCTI_URL", url), ("OPENCTI_TOKEN", token)) if not v]
        raise ConfigError(f"Missing required config: {', '.join(missing)}")
    if not (token.isascii() and token.isprintable()):
        raise ConfigError("OPENCTI_TOKEN contains a line break, control or non-ASCII character")
    _cache = Config(
        url=url.rstrip("/"),  # some pycti versions append "/graphql" as is
        token=token,
        read_only=_as_bool(source, "OPENCTI_READ_ONLY", True),
        timeout=_as_int(source, "OPENCTI_TIMEOUT", 30, 1, 86400),
        ssl_verify=_as_bool(source, "OPENCTI_SSL_VERIFY", True),
        log_level=_log_level(source),
        http_host=_get(source, "MCP_HTTP_HOST") or "127.0.0.1",
        http_port=_as_int(source, "MCP_HTTP_PORT", 8765, 0, 65535),
    )
    return _cache


def reset_config_cache() -> None:
    global _cache
    _cache = None
