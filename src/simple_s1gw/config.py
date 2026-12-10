"""Config and env-file loading."""

from __future__ import annotations

import os
import stat
import tomllib
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import urlsplit


class ConfigError(Exception):
    pass


@dataclass
class Judge:
    name: str
    url: str
    model: str | None = None
    timeout_s: float = 5.0
    api_key_env: str | None = None
    api_key: str | None = field(default=None, repr=False)


@dataclass
class Config:
    judges: dict[str, Judge]
    aliases: dict[str, str]
    fallback: list[str]
    default_timeout_s: float = 5.0
    deadline_s: float = 2.0
    log_path: str | None = None
    log_text: bool = False

    def plan(self, payload: dict) -> tuple[list[str], bool]:
        """Return (judges to try, explicit).

        An explicit judge (a judge name, or a judge's model id) is the only one
        tried. An alias, or no hint, uses the fallback order. Raises KeyError
        for a name that matches nothing, and TypeError for a non-string hint.
        """
        hint = payload.get("judge")
        if hint is None:
            hint = payload.get("model")
        if hint is None:
            return list(self.fallback), False
        if not isinstance(hint, str):
            raise TypeError("judge and model must be strings")
        if hint in self.judges:
            return [hint], True
        for judge in self.judges.values():
            if judge.model and judge.model == hint:
                return [judge.name], True
        if hint in self.aliases:
            first = self.aliases[hint]
            return [first] + [n for n in self.fallback if n != first], False
        raise KeyError(hint)


def check_env_permissions(path: Path) -> None:
    """Refuse an env file that group or others can read (POSIX only)."""
    if os.name == "nt":
        return
    mode = stat.S_IMODE(path.stat().st_mode)
    if mode & 0o077:
        raise ConfigError(f"env file {path} is accessible by others (mode {mode:04o}); run chmod 600")


def load_env_file(path: str | os.PathLike | None) -> dict[str, str]:
    if not path:
        return {}
    p = Path(path).expanduser()
    if not p.is_file():
        raise ConfigError(f"env file not found: {p}")
    check_env_permissions(p)
    values: dict[str, str] = {}
    for raw in p.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        key = key.strip().removeprefix("export ").strip()
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "'\"":
            value = value[1:-1]
        values[key] = value
    return values


def load_config(path: str | os.PathLike, env: dict[str, str] | None = None) -> Config:
    p = Path(path).expanduser()
    try:
        data = tomllib.loads(p.read_text(encoding="utf-8"))
    except OSError as error:
        raise ConfigError(f"cannot read config {p}: {error}") from error
    except tomllib.TOMLDecodeError as error:
        raise ConfigError(f"invalid TOML in {p}: {error}") from error
    env = env or {}
    default_timeout = float(data.get("default_timeout_s", 5.0))
    deadline = float(data.get("deadline_s", 2.0))
    if default_timeout <= 0 or deadline <= 0:
        raise ConfigError("default_timeout_s and deadline_s must be positive")
    judges: dict[str, Judge] = {}
    for name, spec in (data.get("judges") or {}).items():
        if not isinstance(spec, dict) or not spec.get("url"):
            raise ConfigError(f"judge {name!r} needs a url")
        if urlsplit(str(spec["url"])).scheme.lower() not in ("http", "https"):
            raise ConfigError(f"judge {name!r} url must be http or https")
        timeout = float(spec.get("timeout_s", default_timeout))
        if timeout <= 0:
            raise ConfigError(f"judge {name!r} timeout_s must be positive")
        key_env = spec.get("api_key_env")
        judges[name] = Judge(
            name=name,
            url=spec["url"],
            model=spec.get("model"),
            timeout_s=timeout,
            api_key_env=key_env,
            api_key=(env.get(key_env) or os.environ.get(key_env)) if key_env else None,
        )
    if not judges:
        raise ConfigError("config defines no judges")
    aliases = dict(data.get("aliases") or {})
    fallback = list(data["fallback"]) if "fallback" in data else list(judges)
    if not fallback:
        raise ConfigError("fallback must list at least one judge")
    for name in fallback + list(aliases.values()):
        if name not in judges:
            raise ConfigError(f"unknown judge {name!r} in aliases or fallback")
    log = data.get("log") or {}
    return Config(
        judges=judges,
        aliases=aliases,
        fallback=fallback,
        default_timeout_s=default_timeout,
        deadline_s=deadline,
        log_path=log.get("path"),
        log_text=bool(log.get("include_text", False)),
    )
