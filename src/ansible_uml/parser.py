"""Ansible Parser Module - Funktionen zum Parsen von Ansible-Dateien."""

import logging
import os
import re
from dataclasses import dataclass, field, replace
from enum import StrEnum
from typing import NotRequired, TypedDict

import yaml

from ansible_uml.config import load_ansible_cfg

logger = logging.getLogger(__name__)

# Obergrenze für die Expansion von Host-Ranges wie web[0001:9999]
MAX_RANGE_HOSTS = 1000

# Verzeichnisse, die beim Indexieren von Rollen übersprungen werden
_SKIP_DIRS = {".git", ".venv", "venv", "node_modules", "__pycache__"}


class TaskType(StrEnum):
    """Art eines geparsten Tasks."""
    TASK = "task"
    BLOCK = "block"
    ROLE = "role"
    INCLUDE = "include"


class TaskInfo(TypedDict):
    """Geparster Task. Optionale Felder hängen vom Typ ab."""
    name: str
    type: TaskType
    module: NotRequired[str]
    when: NotRequired[list[str]]
    tags: NotRequired[list[str]]
    become: NotRequired[bool]
    become_user: NotRequired[str]
    notify: NotRequired[list[str]]
    # BLOCK
    block_tasks: NotRequired[list["TaskInfo"]]
    # ROLE
    role_name: NotRequired[str]
    tasks_from: NotRequired[str]
    # INCLUDE
    include_file: NotRequired[str]
    include_path: NotRequired[str]
    included_tasks: NotRequired[list["TaskInfo"]]
    recursive: NotRequired[bool]


class HostPattern(TypedDict):
    """Ein Term aus dem hosts:-Feld eines Plays, z. B. ("!", "staging")."""
    op: str
    term: str


class PlayInfo(TypedDict):
    """Geparster Play."""
    hosts: object
    host_patterns: list[HostPattern]
    roles: list[str]
    tasks: list[TaskInfo]
    handlers: list[str]
    handler_listen: dict[str, list[str]]
    # Rolle -> tasks_from-Namen aus roles:-Einträgen in Dict-Form
    role_entry_points: dict[str, list[str]]
    become: NotRequired[bool]
    become_user: NotRequired[str]
    tags: NotRequired[list[str]]


class PlaybookInfo(TypedDict):
    """Geparstes Playbook."""
    name: str
    path: str
    plays: list[PlayInfo]
    imported_playbooks: list[str]


def _module_aliases(*names: str) -> tuple[str, ...]:
    """Liefert Kurzname, ansible.builtin.- und ansible.legacy.-Variante."""
    return tuple(
        alias
        for name in names
        for alias in (name, f"ansible.builtin.{name}", f"ansible.legacy.{name}")
    )


INCLUDE_TASKS_KEYS = _module_aliases("include_tasks", "import_tasks", "include")
INCLUDE_ROLE_KEYS = _module_aliases("include_role", "import_role")
IMPORT_PLAYBOOK_KEYS = _module_aliases("import_playbook")

# Task-Keywords, die kein Modul sind (für die Modulerkennung unbenannter Tasks)
TASK_KEYWORDS = {
    "name", "when", "tags", "become", "become_user", "become_method", "become_flags",
    "become_exe", "notify", "register", "loop", "loop_control", "vars", "args",
    "ignore_errors", "ignore_unreachable", "changed_when", "failed_when", "until",
    "retries", "delay", "delegate_to", "delegate_facts", "run_once", "environment",
    "no_log", "check_mode", "diff", "any_errors_fatal", "async", "poll", "listen",
    "collections", "connection", "debugger", "module_defaults", "throttle", "timeout",
    "remote_user", "port", "block", "rescue", "always",
}


def get_child_tasks(task: TaskInfo) -> list[TaskInfo]:
    """Liefert die verschachtelten Kind-Tasks eines Block-/Include-Tasks."""
    if task.get("type") == TaskType.BLOCK:
        return task.get("block_tasks", [])
    if task.get("type") == TaskType.INCLUDE:
        return task.get("included_tasks", [])
    return []


@dataclass(frozen=True)
class ParseContext:
    """Bündelt die Pfade, die beim Auflösen von Includes gebraucht werden.

    base_path ist die Datei, in der der aktuelle Task steht. search_dirs sind
    zusätzliche Verzeichnisse für relative Includes (Playbook- bzw. tasks/-Verzeichnis
    der Rolle). seen enthält alle Dateien auf dem aktuellen Include-Pfad und
    verhindert Endlosrekursion.
    """
    repo_path: str
    base_path: str
    search_dirs: tuple[str, ...] = ()
    seen: frozenset[str] = frozenset()


@dataclass
class Inventory:
    """Gruppen mit Hosts und die Gruppen-Hierarchie eines oder mehrerer Inventories."""
    groups: dict[str, list[str]] = field(default_factory=dict)
    children: dict[str, list[str]] = field(default_factory=dict)
    is_plugin: bool = False

    def add_group(self, group: str) -> None:
        self.groups.setdefault(group, [])

    def add_hosts(self, group: str, hosts: list[str]) -> None:
        """Fügt Hosts hinzu, ohne vorhandene zu überschreiben oder zu duplizieren."""
        target = self.groups.setdefault(group, [])
        for host in hosts:
            if host not in target:
                target.append(host)

    def add_child(self, parent: str, child: str) -> None:
        self.add_group(parent)
        self.add_group(child)
        target = self.children.setdefault(parent, [])
        if child not in target:
            target.append(child)

    def merge(self, other: "Inventory") -> None:
        for group, hosts in other.groups.items():
            self.add_hosts(group, hosts)
        for parent, children in other.children.items():
            for child in children:
                self.add_child(parent, child)


@dataclass
class AnsibleData:
    """Container für geparste Ansible-Daten."""
    groups: dict[str, list[str]] = field(default_factory=dict)
    group_children: dict[str, list[str]] = field(default_factory=dict)
    playbooks: dict[str, PlaybookInfo] = field(default_factory=dict)
    roles: set[str] = field(default_factory=set)
    role_tasks: dict[str, list[TaskInfo]] = field(default_factory=dict)
    # Rolle -> tasks_from-Name -> Tasks
    role_entry_points: dict[str, dict[str, list[TaskInfo]]] = field(default_factory=dict)
    role_handlers: dict[str, list[str]] = field(default_factory=dict)
    role_dependencies: dict[str, list[str]] = field(default_factory=dict)
    # listen-Topic -> Handler-Namen (aus Plays und Rollen)
    handler_listen: dict[str, list[str]] = field(default_factory=dict)
    external_roles: set[str] = field(default_factory=set)
    missing_roles: set[str] = field(default_factory=set)


# ============================================================
# Dateizugriff
# ============================================================

def _read_text(path: str) -> str:
    """Liest eine Textdatei; Lesefehler werden zu ValueError mit Dateiname."""
    try:
        with open(path, encoding="utf-8") as f:
            return f.read()
    except (OSError, UnicodeDecodeError) as e:
        raise ValueError(f"Konnte Datei nicht lesen: {path}: {e}") from e


def _load_yaml_file(path: str, label: str) -> object:
    """Lädt eine YAML-Datei; bei Fehlern wird gewarnt und None geliefert."""
    try:
        return yaml.safe_load(_read_text(path))
    except (ValueError, yaml.YAMLError) as e:
        logger.warning(f"Konnte {label} nicht laden: {path} - {e}")
        return None


def _yaml_candidates(directory: str, name: str) -> list[str]:
    """main -> [main.yml, main.yaml, main]; mit Endung nur der Name selbst."""
    if name.endswith((".yml", ".yaml")):
        return [os.path.join(directory, name)]
    return [os.path.join(directory, f"{name}{ext}") for ext in (".yml", ".yaml", "")]


# ============================================================
# Rollen
# ============================================================

class RoleIndex:
    """Findet Rollenverzeichnisse; das Repo wird dafür nur einmal durchlaufen.

    roles_path-Einträge (aus ansible.cfg) haben Vorrang vor roles/-Verzeichnissen,
    die irgendwo im Repo liegen.
    """

    def __init__(self, repo_path: str, roles_paths: list[str] | None = None):
        self._dirs: dict[str, str] = {}
        for roles_dir in roles_paths or []:
            self._add_roles_dir(roles_dir)
        for dirpath, dirnames, _ in os.walk(repo_path):
            dirnames[:] = sorted(d for d in dirnames if d not in _SKIP_DIRS)
            if os.path.basename(dirpath) == "roles":
                self._add_roles_dir(dirpath)

    def _add_roles_dir(self, roles_dir: str) -> None:
        if not os.path.isdir(roles_dir):
            return
        for entry in sorted(os.listdir(roles_dir)):
            path = os.path.join(roles_dir, entry)
            if os.path.isdir(path):
                self._dirs.setdefault(entry, path)

    def find(self, role_name: str) -> str | None:
        return self._dirs.get(role_name)


def is_collection_role(role_name: str) -> bool:
    """namespace.collection.role (FQCN) statt einer lokalen Rolle."""
    return role_name.count(".") >= 2


def _load_role_yaml(role_dir: str, subdir: str, name: str) -> tuple[str | None, object]:
    """Lädt <role>/<subdir>/<name>.yml|.yaml; liefert (Pfad, Inhalt)."""
    for path in _yaml_candidates(os.path.join(role_dir, subdir), name):
        if os.path.isfile(path):
            return path, _load_yaml_file(path, f"Rollen-Datei ({subdir})")
    return None, None


def load_role_tasks(role_dir: str, tasks_from: str = "main") -> tuple[str | None, list[dict]]:
    """Lädt tasks/<tasks_from>.yml einer Rolle; liefert (Pfad, rohe Tasks)."""
    path, content = _load_role_yaml(role_dir, "tasks", tasks_from)
    if isinstance(content, list):
        return path, [t for t in content if isinstance(t, dict)]
    return path, []


def find_role_tasks(repo_path: str, role_name: str, index: RoleIndex | None = None) -> list[dict]:
    """Sucht die (rohen) Tasks aus tasks/main.yml einer Rolle."""
    role_dir = (index or RoleIndex(repo_path)).find(role_name)
    if not role_dir:
        return []
    return load_role_tasks(role_dir)[1]


def find_role_dependencies(repo_path: str, role_name: str, index: RoleIndex | None = None) -> list[str]:
    """Sucht die Abhängigkeiten einer Rolle in meta/main.yml."""
    role_dir = (index or RoleIndex(repo_path)).find(role_name)
    if not role_dir:
        return []
    _, meta = _load_role_yaml(role_dir, "meta", "main")
    if not isinstance(meta, dict):
        return []

    result = []
    for dep in meta.get("dependencies") or []:
        name = _role_name(dep)
        if name:
            result.append(name)
    return result


def _parse_handlers(handlers: object) -> tuple[list[str], dict[str, list[str]]]:
    """Liefert Handler-Namen und die listen-Zuordnung (Topic -> Handler)."""
    names: list[str] = []
    listen: dict[str, list[str]] = {}
    for handler in handlers if isinstance(handlers, list) else []:
        if not isinstance(handler, dict):
            continue
        name = str(handler.get("name") or _detect_module(handler) or "unnamed_handler")
        names.append(name)
        for topic in _to_str_list(handler.get("listen")) or []:
            listen.setdefault(topic, []).append(name)
    return names, listen


def find_role_handlers(role_dir: str) -> tuple[list[str], dict[str, list[str]]]:
    """Liest handlers/main.yml einer Rolle."""
    _, content = _load_role_yaml(role_dir, "handlers", "main")
    return _parse_handlers(content)


def _role_name(entry: object) -> str | None:
    """Rollenname aus einem roles:-/dependencies:-Eintrag (String oder Dict)."""
    if isinstance(entry, dict):
        name = entry.get("role") or entry.get("name")
        return str(name) if name else None
    return str(entry) if entry else None


# ============================================================
# Tasks
# ============================================================

def resolve_include_path(ctx: ParseContext, task_file: str) -> str | None:
    """Löst eine Include-Datei wie Ansible relativ zur einbindenden Datei auf."""
    if not task_file or "{{" in task_file:
        return None
    if os.path.isabs(task_file):
        return task_file if os.path.isfile(task_file) else None

    dirs = [os.path.dirname(ctx.base_path), *ctx.search_dirs, ctx.repo_path]
    for directory in dirs:
        path = os.path.normpath(os.path.join(directory, task_file))
        if os.path.isfile(path):
            return path
    return None


def _load_task_file(path: str) -> list[dict]:
    content = _load_yaml_file(path, "Task-Datei")
    if isinstance(content, list):
        return [t for t in content if isinstance(t, dict)]
    return []


def load_included_tasks(ctx: ParseContext, task_file: str) -> list[dict]:
    """Lädt eingebundene Task-Dateien (rohe Tasks)."""
    path = resolve_include_path(ctx, task_file)
    return _load_task_file(path) if path else []


def _to_str_list(value: object) -> list[str] | None:
    """Normalisiert einen Skalar oder eine Liste zu einer String-Liste (oder None)."""
    if value is None:
        return None
    if isinstance(value, list):
        return [str(v) for v in value]
    return [str(value)]


def _find_key(task: dict, keys: tuple[str, ...]) -> object:
    """Wert des ersten vorhandenen Schlüssels aus keys (oder None)."""
    for key in keys:
        if key in task:
            return task[key]
    return None


def _detect_module(task: dict) -> str | None:
    """Ermittelt den Modulnamen eines Tasks (erster Nicht-Keyword-Schlüssel)."""
    for key in ("action", "local_action"):
        value = task.get(key)
        if isinstance(value, dict) and value.get("module"):
            return str(value["module"])
        if isinstance(value, str) and value.split():
            return value.split()[0]
    for key in task:
        key = str(key)
        if key in TASK_KEYWORDS or key.startswith("with_") or key in ("action", "local_action"):
            continue
        return key
    return None


def _include_file_name(value: object) -> str:
    """Dateiname aus include_tasks: datei.yml, {file: ...} oder include: datei.yml a=b."""
    if isinstance(value, dict):
        value = value.get("file") or value.get("_raw_params") or ""
    text = str(value or "").strip()
    return text.split()[0] if text and "{{" not in text else text


def extract_task_info(task: dict, ctx: ParseContext) -> TaskInfo:
    """Extrahiert Informationen aus einem Task."""
    module = _detect_module(task)
    task_info: TaskInfo = {
        "name": str(task.get("name") or module or "unnamed_task"),
        "type": TaskType.TASK,
    }
    if module:
        task_info["module"] = module

    when = _to_str_list(task.get("when"))
    if when is not None:
        task_info["when"] = when

    tags = _to_str_list(task.get("tags"))
    if tags is not None:
        task_info["tags"] = tags

    if task.get("become"):
        task_info["become"] = True
        if task.get("become_user"):
            task_info["become_user"] = str(task["become_user"])

    notify = task.get("notify")
    if notify:
        task_info["notify"] = _to_str_list(notify) or []

    # block / rescue / always
    if "block" in task:
        task_info["type"] = TaskType.BLOCK
        task_info["block_tasks"] = [
            extract_task_info(t, ctx)
            for section in ("block", "rescue", "always")
            for t in task.get(section) or []
            if isinstance(t, dict)
        ]
        return task_info

    # include_role / import_role (auch als FQCN)
    role_info = _find_key(task, INCLUDE_ROLE_KEYS)
    if role_info:
        task_info["type"] = TaskType.ROLE
        task_info["role_name"] = _role_name(role_info) or ""
        if isinstance(role_info, dict) and role_info.get("tasks_from"):
            task_info["tasks_from"] = str(role_info["tasks_from"])
        return task_info

    # include_tasks / import_tasks / include (auch als FQCN)
    include_value = _find_key(task, INCLUDE_TASKS_KEYS)
    if include_value:
        include_file = _include_file_name(include_value)
        task_info["type"] = TaskType.INCLUDE
        task_info["include_file"] = include_file
        task_info["included_tasks"] = []

        path = resolve_include_path(ctx, include_file)
        task_info["include_path"] = path or ""
        if not path:
            return task_info
        if path in ctx.seen:
            logger.warning(f"Rekursives Include übersprungen: {path}")
            task_info["recursive"] = True
            return task_info

        child_ctx = replace(ctx, base_path=path, seen=ctx.seen | {path})
        task_info["included_tasks"] = [
            extract_task_info(t, child_ctx) for t in _load_task_file(path)
        ]

    return task_info


def _collect_roles_from_tasks(
    tasks: list[TaskInfo],
    roles: set[str],
    entry_points: dict[str, set[str]] | None = None,
) -> None:
    """Sammelt Rollen (und tasks_from-Einstiegspunkte) rekursiv aus Tasks."""
    for task in tasks:
        if task["type"] == TaskType.ROLE:
            role_name = task.get("role_name")
            if not role_name:
                continue
            roles.add(role_name)
            tasks_from = task.get("tasks_from")
            if entry_points is not None and tasks_from:
                entry_points.setdefault(role_name, set()).add(tasks_from)
        else:
            _collect_roles_from_tasks(get_child_tasks(task), roles, entry_points)


# ============================================================
# Inventories
# ============================================================

_RANGE_RE = re.compile(r"\[([0-9a-zA-Z]+):([0-9a-zA-Z]+)(?::(\d+))?\]")


def expand_host_range(host: str) -> list[str]:
    """Expandiert Ansible-Host-Ranges: web[01:03] -> web01, web02, web03."""
    match = _RANGE_RE.search(host)
    if not match:
        return [host]

    start, end, stride_text = match.groups()
    stride = int(stride_text or 1)
    if start.isdigit() and end.isdigit():
        width = len(start) if start.startswith("0") and len(start) > 1 else 0
        values = [str(i).zfill(width) for i in range(int(start), int(end) + 1, stride)]
    elif len(start) == 1 and len(end) == 1 and start.isalpha() and end.isalpha():
        values = [chr(c) for c in range(ord(start), ord(end) + 1, stride)]
    else:
        return [host]

    prefix, suffix = host[:match.start()], host[match.end():]
    result: list[str] = []
    for value in values:
        result.extend(expand_host_range(f"{prefix}{value}{suffix}"))
        if len(result) > MAX_RANGE_HOSTS:
            logger.warning(f"Host-Range zu groß, nicht expandiert: {host}")
            return [host]
    return result


def _parse_yaml_group(inv: Inventory, group_name: str, content: object) -> None:
    """Rekursiv YAML-Inventory-Gruppen parsen, inkl. children."""
    inv.add_group(group_name)
    if not isinstance(content, dict):
        return

    hosts = content.get("hosts")
    if isinstance(hosts, dict):
        for host in hosts:
            inv.add_hosts(group_name, expand_host_range(str(host)))

    children = content.get("children")
    if isinstance(children, dict):
        for child_name, child_content in children.items():
            inv.add_child(group_name, str(child_name))
            _parse_yaml_group(inv, str(child_name), child_content)


_INI_SECTION_RE = re.compile(r"^\[([^:\]]+)(?::(\w+))?\]$")


def _parse_ini_text(text: str) -> Inventory:
    inv = Inventory()
    current_group = "ungrouped"
    current_section = "hosts"

    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line or line.startswith(("#", ";")):
            continue

        match = _INI_SECTION_RE.match(line)
        if match:
            current_group = match.group(1)
            current_section = match.group(2) or "hosts"
            inv.add_group(current_group)
            continue

        entry = line.split()[0]
        if current_section == "hosts":
            inv.add_hosts(current_group, expand_host_range(entry))
        elif current_section == "children":
            inv.add_child(current_group, entry)

    return inv


def parse_ini_inventory(inv_path: str) -> Inventory:
    """Parst ein INI-Format Inventory."""
    return _parse_ini_text(_read_text(inv_path))


def parse_inventory(inv_path: str) -> Inventory:
    """Parst ein Inventory (YAML oder INI)."""
    text = _read_text(inv_path)
    try:
        inv_data = yaml.safe_load(text)
    except yaml.YAMLError:
        inv_data = None

    if isinstance(inv_data, dict):
        inv = Inventory()
        if "plugin" in inv_data:
            logger.info(f"Inventory-Plugin übersprungen: {inv_path}")
            inv.is_plugin = True
            return inv
        for group, content in inv_data.items():
            _parse_yaml_group(inv, str(group), content)
        return inv

    return _parse_ini_text(text)


def is_inventory_plugin(path: str) -> bool:
    """True, wenn die Datei eine Inventory-Plugin-Konfiguration (plugin: ...) ist."""
    try:
        content = yaml.safe_load(_read_text(path))
    except (ValueError, yaml.YAMLError):
        return False
    return isinstance(content, dict) and "plugin" in content


# ============================================================
# Playbooks
# ============================================================

def parse_host_patterns(hosts: object) -> list[HostPattern]:
    """Zerlegt das hosts:-Feld in Terme mit Operator (''/'!'/'&').

    Beispiele: "web:db" -> web, db; ["web", "!staging"]; "web:&prod".
    Jinja-Ausdrücke bleiben ein einzelner Term.
    """
    if hosts is None:
        return []
    raw = [str(h) for h in hosts] if isinstance(hosts, list) else [str(hosts)]

    patterns: list[HostPattern] = []
    for item in raw:
        item = item.strip()
        if "{{" in item:
            terms = [item]
        elif "," in item:
            terms = item.split(",")
        else:
            # Doppelpunkt trennt, außer innerhalb von [..] (Slices wie web[0:2])
            terms = re.split(r":(?![^\[]*\])", item)
        for term in terms:
            term = term.strip()
            if not term:
                continue
            op = term[0] if term[0] in "!&" else ""
            name = term[1:].strip() if op else term
            if name:
                patterns.append({"op": op, "term": name})
    return patterns


def is_playbook_content(content: object) -> bool:
    """True, wenn der YAML-Inhalt ein Playbook ist (Liste von Plays/Imports)."""
    if not isinstance(content, list) or not content:
        return False
    return all(
        isinstance(play, dict)
        and ("hosts" in play or _find_key(play, IMPORT_PLAYBOOK_KEYS) is not None)
        for play in content
    )


def parse_playbook(pb_path: str, repo_path: str) -> PlaybookInfo:
    """Parst ein Playbook und extrahiert alle relevanten Informationen."""
    result: PlaybookInfo = {
        "name": os.path.basename(pb_path),
        "path": pb_path,
        "plays": [],
        "imported_playbooks": [],
    }

    try:
        pb_data = yaml.safe_load(_read_text(pb_path))
    except yaml.YAMLError as e:
        raise ValueError(f"Ungültiges YAML in {pb_path}: {e}") from e

    if not pb_data or not isinstance(pb_data, list):
        logger.warning(f"Leeres oder ungültiges Playbook: {pb_path}")
        return result

    pb_dir = os.path.dirname(pb_path)
    ctx = ParseContext(repo_path, pb_path, (pb_dir,), frozenset({os.path.normpath(pb_path)}))

    for play in pb_data:
        if not isinstance(play, dict):
            continue

        import_pb = _find_key(play, IMPORT_PLAYBOOK_KEYS)
        if import_pb:
            resolved = os.path.normpath(os.path.join(pb_dir, _include_file_name(import_pb)))
            result["imported_playbooks"].append(resolved)
            continue

        handlers, handler_listen = _parse_handlers(play.get("handlers"))
        play_info: PlayInfo = {
            "hosts": play.get("hosts"),
            "host_patterns": parse_host_patterns(play.get("hosts")),
            "roles": [],
            "tasks": [],
            "handlers": handlers,
            "handler_listen": handler_listen,
            "role_entry_points": {},
        }

        if play.get("become"):
            play_info["become"] = True
            if play.get("become_user"):
                play_info["become_user"] = str(play["become_user"])

        play_tags = _to_str_list(play.get("tags"))
        if play_tags is not None:
            play_info["tags"] = play_tags

        for role in play.get("roles") or []:
            role_name = _role_name(role)
            if not role_name:
                continue
            play_info["roles"].append(role_name)
            if isinstance(role, dict) and role.get("tasks_from"):
                play_info["role_entry_points"].setdefault(role_name, []).append(str(role["tasks_from"]))

        play_info["tasks"] = [
            extract_task_info(task, ctx)
            for section in ("pre_tasks", "tasks", "post_tasks")
            for task in play.get(section) or []
            if isinstance(task, dict)
        ]

        result["plays"].append(play_info)

    return result


# ============================================================
# Gesamt
# ============================================================

def _role_context(repo_path: str, role_dir: str, tasks_path: str) -> ParseContext:
    return ParseContext(
        repo_path, tasks_path, (os.path.join(role_dir, "tasks"),),
        frozenset({os.path.normpath(tasks_path)}),
    )


def _load_roles(data: AnsibleData, repo_path: str, index: RoleIndex,
                entry_points: dict[str, set[str]]) -> None:
    """Lädt Tasks, Handler und Abhängigkeiten aller Rollen (transitiv)."""
    pending = sorted(data.roles)
    processed: set[str] = set()

    while pending:
        role_name = pending.pop(0)
        if role_name in processed:
            continue
        processed.add(role_name)
        data.roles.add(role_name)

        role_dir = index.find(role_name)
        if not role_dir:
            if is_collection_role(role_name):
                data.external_roles.add(role_name)
            else:
                data.missing_roles.add(role_name)
            data.role_tasks[role_name] = []
            continue

        new_roles: set[str] = set()
        tasks_path, raw_tasks = load_role_tasks(role_dir)
        tasks = (
            [extract_task_info(t, _role_context(repo_path, role_dir, tasks_path)) for t in raw_tasks]
            if tasks_path else []
        )
        data.role_tasks[role_name] = tasks
        _collect_roles_from_tasks(tasks, new_roles, entry_points)

        for tasks_from in sorted(entry_points.get(role_name, set())):
            ep_path, ep_raw = load_role_tasks(role_dir, tasks_from)
            if not ep_path:
                continue
            ep_tasks = [extract_task_info(t, _role_context(repo_path, role_dir, ep_path)) for t in ep_raw]
            data.role_entry_points.setdefault(role_name, {})[tasks_from] = ep_tasks
            _collect_roles_from_tasks(ep_tasks, new_roles, entry_points)

        handlers, listen = find_role_handlers(role_dir)
        if handlers:
            data.role_handlers[role_name] = handlers
        for topic, names in listen.items():
            data.handler_listen.setdefault(topic, []).extend(names)

        deps = find_role_dependencies(repo_path, role_name, index)
        if deps:
            data.role_dependencies[role_name] = deps
        new_roles.update(deps)

        pending.extend(sorted(new_roles - processed))


def parse_all(inventory_paths: list[str], playbook_paths: list[str], repo_path: str) -> AnsibleData:
    """Parst alle Inventories und Playbooks."""
    data = AnsibleData()

    inventory = Inventory()
    for inv_path in inventory_paths:
        inventory.merge(parse_inventory(inv_path))
    data.groups = inventory.groups
    data.group_children = inventory.children

    # Playbooks parsen (inkl. import_playbook-Auflösung)
    entry_points: dict[str, set[str]] = {}
    parsed_paths: set[str] = set()
    pending = [os.path.normpath(p) for p in playbook_paths]

    while pending:
        pb_path = pending.pop(0)
        if pb_path in parsed_paths:
            continue
        parsed_paths.add(pb_path)

        pb_data = parse_playbook(pb_path, repo_path)
        data.playbooks[pb_path] = pb_data

        for play in pb_data["plays"]:
            data.roles.update(play["roles"])
            for role_name, names in play["role_entry_points"].items():
                entry_points.setdefault(role_name, set()).update(names)
            _collect_roles_from_tasks(play["tasks"], data.roles, entry_points)
            for topic, names in play["handler_listen"].items():
                data.handler_listen.setdefault(topic, []).extend(names)

        for imp_path in pb_data["imported_playbooks"]:
            if os.path.isfile(imp_path) and imp_path not in parsed_paths:
                pending.append(imp_path)

    config = load_ansible_cfg(repo_path)
    _load_roles(data, repo_path, RoleIndex(repo_path, config.roles_path), entry_points)
    return data
