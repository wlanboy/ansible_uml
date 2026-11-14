"""Liest die für die Visualisierung relevanten Einträge aus ansible.cfg."""

import configparser
import logging
import os
from dataclasses import dataclass, field

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class AnsibleConfig:
    """Absolute Pfade aus [defaults] inventory und roles_path."""
    inventory: list[str] = field(default_factory=list)
    roles_path: list[str] = field(default_factory=list)


def _split_paths(value: str, separators: str, base_dir: str) -> list[str]:
    """Zerlegt eine Pfadliste und löst relative Einträge gegen base_dir auf."""
    parts = [value]
    for sep in separators:
        parts = [p for part in parts for p in part.split(sep)]
    result = []
    for part in parts:
        part = part.strip()
        if not part:
            continue
        path = os.path.expanduser(part)
        if not os.path.isabs(path):
            path = os.path.join(base_dir, path)
        result.append(os.path.normpath(path))
    return result


def load_ansible_cfg(repo_path: str) -> AnsibleConfig:
    """Liest <repo>/ansible.cfg; fehlt die Datei, kommt eine leere Konfiguration zurück."""
    cfg_path = os.path.join(repo_path, "ansible.cfg")
    if not os.path.isfile(cfg_path):
        return AnsibleConfig()

    parser = configparser.ConfigParser(interpolation=None, inline_comment_prefixes=(";", "#"))
    try:
        parser.read(cfg_path, encoding="utf-8")
    except (configparser.Error, OSError, UnicodeDecodeError) as e:
        logger.warning(f"Konnte ansible.cfg nicht lesen: {cfg_path} - {e}")
        return AnsibleConfig()

    inventory = parser.get("defaults", "inventory", fallback="")
    roles_path = parser.get("defaults", "roles_path", fallback="")
    return AnsibleConfig(
        # inventory ist komma-separiert, roles_path doppelpunkt-separiert
        inventory=_split_paths(inventory, ",", repo_path),
        roles_path=_split_paths(roles_path, ":", repo_path),
    )
