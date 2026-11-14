"""Findet Inventories und Playbooks in einem Repo und klont Git-Repos bei Bedarf."""

import glob
import logging
import os
import re
import shutil
import tempfile
import threading
import time
from dataclasses import dataclass

import git
import yaml

from ansible_uml.config import load_ansible_cfg
from ansible_uml.parser import is_inventory_plugin, is_playbook_content

logger = logging.getLogger(__name__)

CLONE_TIMEOUT_SECONDS = 120
CACHE_TTL_SECONDS = 3600
TEMP_PREFIX = "ansible_uml_"

INVENTORY_DIR_NAMES = ("inventory", "inventories")
ROOT_INVENTORY_NAMES = (
    "hosts", "hosts.yml", "hosts.yaml", "hosts.ini",
    "inventory.yml", "inventory.yaml", "inventory.ini",
)
# Erlaubte Endungen für statische Inventories (ohne Endung ist üblich, z. B. "production")
INVENTORY_SUFFIXES = {"", ".yml", ".yaml", ".ini"}
# Pfadteile, die nie Inventories oder Playbooks enthalten
EXCLUDED_PARTS = {"group_vars", "host_vars", ".git"}

_BRANCH_RE = re.compile(r"^[\w][\w./-]*$")


# ============================================================
# Repo auflösen
# ============================================================

def validate_branch(branch: str) -> str:
    """Prüft einen Branch-/Tag-Namen; leerer String = Default-Branch."""
    branch = branch.strip()
    if branch and (not _BRANCH_RE.match(branch) or ".." in branch):
        raise ValueError(f"Ungültiger Branch-Name: {branch}")
    return branch


def clone_repo(url: str, target_dir: str, branch: str = "", timeout: float = CLONE_TIMEOUT_SECONDS) -> None:
    """Flacher Klon (depth=1) mit Timeout; fragt nie interaktiv nach Zugangsdaten."""
    git.Git.check_unsafe_protocols(url)
    args = ["--depth=1", "--single-branch"]
    if branch:
        args += ["--branch", branch]
    git.Git().clone(
        *args, "--", url, target_dir,
        kill_after_timeout=timeout,
        env={"GIT_TERMINAL_PROMPT": "0"},
    )


@dataclass
class _CacheEntry:
    path: str
    last_used: float


class RepoCache:
    """Hält geklonte Repos für eine begrenzte Zeit vor und räumt sie danach weg.

    Alle Klone liegen unter einem eigenen Basisverzeichnis, das beim Shutdown
    vollständig gelöscht wird.
    """

    def __init__(self, ttl: float = CACHE_TTL_SECONDS, base_dir: str | None = None):
        self.ttl = ttl
        self.base_dir = base_dir or tempfile.mkdtemp(prefix=TEMP_PREFIX)
        os.makedirs(self.base_dir, exist_ok=True)
        self._entries: dict[tuple[str, str], _CacheEntry] = {}
        self._lock = threading.Lock()

    def get(self, url: str, branch: str = "") -> str:
        """Liefert den Pfad eines (ggf. frisch geklonten) Repos."""
        self.purge_expired()
        key = (url, branch)
        with self._lock:
            entry = self._entries.get(key)
            if entry and os.path.isdir(entry.path):
                entry.last_used = time.monotonic()
                return entry.path

        target = tempfile.mkdtemp(dir=self.base_dir)
        try:
            clone_repo(url, target, branch)
        except Exception:
            shutil.rmtree(target, ignore_errors=True)
            raise

        with self._lock:
            self._entries[key] = _CacheEntry(target, time.monotonic())
        return target

    def owns(self, path: str) -> bool:
        """True, wenn path innerhalb des Cache-Verzeichnisses liegt."""
        base = os.path.realpath(self.base_dir)
        return os.path.commonpath([base, os.path.realpath(path)]) == base

    def purge_expired(self) -> None:
        now = time.monotonic()
        with self._lock:
            expired = [k for k, e in self._entries.items() if now - e.last_used > self.ttl]
            paths = [self._entries.pop(k).path for k in expired]
        for path in paths:
            logger.info(f"Entferne abgelaufenen Klon: {path}")
            shutil.rmtree(path, ignore_errors=True)

    def cleanup(self) -> None:
        with self._lock:
            self._entries.clear()
        shutil.rmtree(self.base_dir, ignore_errors=True)


def remove_stale_temp_dirs(max_age: float = CACHE_TTL_SECONDS) -> None:
    """Löscht Klon-Verzeichnisse früherer Läufe (z. B. nach einem Absturz)."""
    now = time.time()
    for path in glob.glob(os.path.join(tempfile.gettempdir(), f"{TEMP_PREFIX}*")):
        try:
            if os.path.isdir(path) and now - os.path.getmtime(path) > max_age:
                shutil.rmtree(path, ignore_errors=True)
        except OSError:
            continue


def resolve_repo(repo_input: str, cache: RepoCache, branch: str = "") -> str:
    """Lokaler Pfad bleibt wie er ist, alles andere wird als Git-URL geklont."""
    repo_input = repo_input.strip()
    if os.path.isdir(repo_input):
        return os.path.abspath(repo_input)
    if os.path.exists(repo_input):
        raise ValueError(f"Kein Verzeichnis: {repo_input}")
    return cache.get(repo_input, validate_branch(branch))


# ============================================================
# Dateien finden
# ============================================================

def _has_excluded_part(path: str, repo_path: str) -> bool:
    parts = os.path.relpath(path, repo_path).split(os.sep)
    return bool(EXCLUDED_PARTS.intersection(parts))


def _is_static_inventory_file(path: str) -> bool:
    """Filtert README, Skripte und dynamische Inventories heraus."""
    if os.path.splitext(path)[1].lower() not in INVENTORY_SUFFIXES:
        return False
    if os.path.basename(path).startswith("."):
        return False
    if os.access(path, os.X_OK):
        return False  # ausführbar = dynamisches Inventory-Skript
    try:
        with open(path, "rb") as f:
            head = f.read(2)
    except OSError:
        return False
    if head == b"#!":
        return False
    return not is_inventory_plugin(path)


def _expand_inventory_source(path: str) -> list[str]:
    """Ein inventory-Eintrag aus ansible.cfg kann Datei oder Verzeichnis sein."""
    if os.path.isfile(path):
        return [path]
    if os.path.isdir(path):
        return [
            f for f in glob.glob(os.path.join(path, "**", "*"), recursive=True)
            if os.path.isfile(f)
        ]
    return []


def find_inventories(repo_path: str) -> list[str]:
    """Sucht statische Inventory-Dateien (inventory/-Verzeichnisse, Root, ansible.cfg)."""
    candidates: set[str] = set()
    for dir_name in INVENTORY_DIR_NAMES:
        pattern = os.path.join(repo_path, "**", dir_name, "**", "*")
        candidates.update(glob.glob(pattern, recursive=True))

    for name in ROOT_INVENTORY_NAMES:
        candidates.add(os.path.join(repo_path, name))

    for source in load_ansible_cfg(repo_path).inventory:
        candidates.update(_expand_inventory_source(source))

    return sorted(
        f for f in candidates
        if os.path.isfile(f)
        and not _has_excluded_part(f, repo_path)
        and _is_static_inventory_file(f)
    )


def _is_playbook_file(path: str) -> bool:
    try:
        with open(path, encoding="utf-8") as f:
            content = yaml.safe_load(f)
    except (OSError, UnicodeDecodeError, yaml.YAMLError) as e:
        logger.warning(f"Konnte Datei nicht lesen: {path} - {e}")
        return False
    return is_playbook_content(content)


def find_playbooks(repo_path: str) -> list[str]:
    """Sucht Playbooks in playbooks/ (rekursiv) und im Repo-Root."""
    patterns = [
        os.path.join(repo_path, "**", "playbooks", "**", "*.yml"),
        os.path.join(repo_path, "**", "playbooks", "**", "*.yaml"),
        os.path.join(repo_path, "*.yml"),
        os.path.join(repo_path, "*.yaml"),
    ]
    excluded = EXCLUDED_PARTS | {"roles", *INVENTORY_DIR_NAMES}
    candidates: set[str] = set()
    for pattern in patterns:
        candidates.update(glob.glob(pattern, recursive=True))

    result = []
    for path in sorted(candidates):
        parts = os.path.relpath(path, repo_path).split(os.sep)
        if excluded.intersection(parts):
            continue
        if _is_playbook_file(path):
            result.append(path)
    return result


def relative_paths(paths: list[str], repo_path: str) -> list[str]:
    """Pfade relativ zum Repo (für die Anzeige)."""
    return [os.path.relpath(p, repo_path) for p in paths]


def resolve_selection(selection: list[str], repo_path: str) -> list[str]:
    """Relative Pfade aus dem Formular wieder zu Pfaden im Repo machen."""
    return [os.path.normpath(os.path.join(repo_path, p)) for p in selection]
