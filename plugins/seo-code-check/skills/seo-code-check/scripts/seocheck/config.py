"""Per-site settings and declared exceptions."""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path

CONFIG_NAME = "seo-code-check.json"
PLATFORMS = ("cloudflare-pages", "server", "other")
MIN_REASON = 20
KNOWN_KEYS = {"baseUrl", "platform", "ignore"}


class ConfigError(Exception):
    pass


@dataclass
class Exception_:
    rule: str
    reason: str
    file: str | None = None
    used: bool = False


@dataclass
class Config:
    path: Path | None = None
    base_url: str | None = None
    platform: str | None = None
    ignore: list[Exception_] = field(default_factory=list)


def find_config(site_dir: Path, explicit: str | None) -> Path | None:
    if explicit:
        path = Path(explicit)
        if not path.is_file():
            raise ConfigError(f"no existe el archivo de configuración {explicit}")
        return path
    # Never inside the built folder: it would be published with the site.
    for folder in (Path.cwd(), site_dir.resolve().parent):
        if (folder / CONFIG_NAME).is_file():
            return folder / CONFIG_NAME
    return None


def load_config(path: Path | None, known_rules: set[str]) -> Config:
    if path is None:
        return Config()
    try:
        data = json.loads(path.read_text())
    except ValueError as error:
        raise ConfigError(f"{path}: JSON inválido ({error})") from error
    if not isinstance(data, dict) or set(data) - KNOWN_KEYS:
        raise ConfigError(f"{path}: solo se aceptan las claves {sorted(KNOWN_KEYS)}")
    platform = data.get("platform")
    if platform is not None and platform not in PLATFORMS:
        raise ConfigError(f"{path}: platform debe ser uno de {PLATFORMS}")
    base_url = data.get("baseUrl")
    if base_url is not None and not (isinstance(base_url, str) and base_url.startswith(("http://", "https://"))):
        raise ConfigError(f"{path}: baseUrl debe ser una dirección, como https://example.com")
    config = Config(path=path, base_url=base_url, platform=platform)
    for index, entry in enumerate(data.get("ignore", []), 1):
        if not isinstance(entry, dict) or set(entry) - {"rule", "file", "reason"}:
            raise ConfigError(f"{path}: la excepción {index} solo acepta rule, file y reason")
        rule = entry.get("rule")
        if rule not in known_rules:
            raise ConfigError(f"{path}: la excepción {index} nombra una regla que no existe ({rule!r})")
        reason = entry.get("reason")
        # An exception with no written reason is indistinguishable from a forgotten bug.
        if not isinstance(reason, str) or len(reason.strip()) < MIN_REASON:
            raise ConfigError(
                f"{path}: la excepción {index} ({rule}) no trae motivo. Escribe en «reason» por qué "
                f"no aplica en este sitio (al menos {MIN_REASON} caracteres); sin motivo no se apaga."
            )
        file = entry.get("file")
        if file is not None and not isinstance(file, str):
            raise ConfigError(f"{path}: en la excepción {index}, «file» debe ser texto")
        config.ignore.append(Exception_(rule, reason.strip(), file))
    return config
