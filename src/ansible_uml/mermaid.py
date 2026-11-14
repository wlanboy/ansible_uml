"""Mermaid Generator Module - Erzeugt Mermaid-Diagramme aus Ansible-Daten."""

import logging
import os
import re
from dataclasses import dataclass, field

from ansible_uml.parser import (
    AnsibleData,
    HostPattern,
    PlayInfo,
    TaskInfo,
    TaskType,
    get_child_tasks,
)

logger = logging.getLogger(__name__)

LAYOUTS = ("TD", "LR", "BT", "RL")

# Styles für verschiedene Node-Typen
STYLES = [
    "classDef groupClass fill:#e1f5fe,stroke:#01579b,stroke-width:2px,color:#212121",
    "classDef hostClass fill:#fff3e0,stroke:#e65100,stroke-width:1px,color:#212121",
    "classDef playbookClass fill:#e8f5e9,stroke:#1b5e20,stroke-width:3px,color:#212121",
    "classDef roleClass fill:#f3e5f5,stroke:#4a148c,stroke-width:2px,color:#212121",
    "classDef externalRoleClass fill:#f5f5f5,stroke:#4a148c,stroke-width:1px,stroke-dasharray: 5 5,color:#212121",
    "classDef taskClass fill:#fafafa,stroke:#616161,stroke-width:1px,color:#212121",
    "classDef handlerClass fill:#fff8e1,stroke:#ff6f00,stroke-width:1px,stroke-dasharray: 5 5,color:#212121",
    "classDef includeClass fill:#e0f2f1,stroke:#00695c,stroke-width:1px,color:#212121",
    "classDef tagClass fill:#e8eaf6,stroke:#283593,stroke-width:1px,stroke-dasharray: 3 3,color:#212121",
    "classDef becomeClass fill:#fce4ec,stroke:#b71c1c,stroke-width:1px,stroke-dasharray: 3 3,color:#212121",
    "classDef patternClass fill:#ffffff,stroke:#01579b,stroke-width:1px,stroke-dasharray: 5 5,color:#212121",
]

# Edge-Labels je Operator im hosts:-Pattern
_PATTERN_EDGE_LABELS = {"": "runs", "&": "runs (intersect)", "!": "excluded"}

# Zeichen, die in Host-Patterns auf Wildcards/Regex hindeuten
_PATTERN_CHARS = re.compile(r"[*?\[\]~{}]")


@dataclass(frozen=True)
class DiagramOptions:
    """Steuert, welche Node-Arten im Diagramm erscheinen."""
    show_hosts: bool = True
    show_tasks: bool = True
    show_handlers: bool = True
    show_tags: bool = True
    show_become: bool = True


@dataclass
class DiagramNodes:
    """Container für gesammelte Diagram-Nodes (für die classDef-Zuweisung)."""
    groups: set[str] = field(default_factory=set)
    hosts: set[str] = field(default_factory=set)
    playbooks: set[str] = field(default_factory=set)
    roles: set[str] = field(default_factory=set)
    external_roles: set[str] = field(default_factory=set)
    tasks: set[str] = field(default_factory=set)
    handlers: set[str] = field(default_factory=set)
    includes: set[str] = field(default_factory=set)
    tags: set[str] = field(default_factory=set)
    becomes: set[str] = field(default_factory=set)
    patterns: set[str] = field(default_factory=set)


# Reihenfolge der class-Zeilen: (Feld in DiagramNodes, classDef-Name)
_CLASS_ASSIGNMENTS = [
    ("groups", "groupClass"),
    ("hosts", "hostClass"),
    ("playbooks", "playbookClass"),
    ("roles", "roleClass"),
    ("external_roles", "externalRoleClass"),
    ("tasks", "taskClass"),
    ("handlers", "handlerClass"),
    ("includes", "includeClass"),
    ("tags", "tagClass"),
    ("becomes", "becomeClass"),
    ("patterns", "patternClass"),
]


@dataclass
class DiagramBuilder:
    """Sammelt Zeilen, Nodes und Verbindungen während der Diagramm-Erzeugung."""
    lines: list[str] = field(default_factory=list)
    connections: list[str] = field(default_factory=list)
    nodes: DiagramNodes = field(default_factory=DiagramNodes)
    options: DiagramOptions = field(default_factory=DiagramOptions)
    repo_path: str = ""
    counter: int = 0
    # aus AnsibleData vorberechnet (für Host-Patterns und notify)
    known_hosts: set[str] = field(default_factory=set)
    known_handlers: set[str] = field(default_factory=set)
    handler_listen: dict[str, list[str]] = field(default_factory=dict)
    # (Art, Schlüssel) -> vergebene ID; verhindert Kollisionen wie web.prod/web_prod
    _ids: dict[tuple[str, str], str] = field(default_factory=dict)
    _used_ids: set[str] = field(default_factory=set)
    # bereits definierte Nodes (Definition nur einmal schreiben)
    _defined: set[str] = field(default_factory=set)
    _connection_set: set[str] = field(default_factory=set)

    def add_line(self, line: str) -> None:
        self.lines.append(line)

    def add_connection(self, connection: str) -> None:
        """Fügt eine Kante hinzu; identische Kanten werden nur einmal geschrieben."""
        if connection not in self._connection_set:
            self._connection_set.add(connection)
            self.connections.append(connection)

    def rel_path(self, path: str) -> str:
        """Pfad relativ zum Repo (für Labels und stabile IDs), sonst der Dateiname."""
        if self.repo_path and path:
            rel = os.path.relpath(path, self.repo_path)
            if not rel.startswith(".."):
                return rel
        return os.path.basename(path)

    def node_id(self, kind: str, key: str) -> str:
        """Stabile, eindeutige ID für ein benanntes Objekt (Gruppe, Host, Rolle ...)."""
        ident = (kind, key)
        if ident in self._ids:
            return self._ids[ident]
        base = f"{kind}_{sanitize(key)}"
        candidate, suffix = base, 2
        while candidate in self._used_ids:
            candidate = f"{base}_{suffix}"
            suffix += 1
        self._ids[ident] = candidate
        self._used_ids.add(candidate)
        return candidate

    def next_node_id(self, kind: str = "task") -> str:
        """Fortlaufende ID für unbenannte Nodes (task_3, block_4, tags_5 ...)."""
        node_id = f"{kind}_{self.counter}"
        self.counter += 1
        return node_id

    def define(self, node_id: str, definition: str) -> bool:
        """Schreibt eine Node-Definition, falls noch nicht geschehen. True = neu."""
        if node_id in self._defined:
            return False
        self._defined.add(node_id)
        self.add_line(f"        {definition}")
        return True


def sanitize(text: str) -> str:
    """Bereinigt Text für Mermaid-Node-IDs."""
    text = text.strip()
    text = re.sub(r"[^\w\-]", "_", text)
    text = re.sub(r"__+", "_", text)
    if re.match(r"^\d", text):
        text = f"id_{text}"
    return text


_LABEL_ESCAPES = {
    "#": "#35;",
    '"': "#quot;",
    "<": "#lt;",
    ">": "#gt;",
    "`": "#96;",
}


def escape_label(text: object) -> str:
    """Escaped Zeichen, die Mermaid in Labels sonst interpretiert, als Entity-Codes."""
    return "".join(_LABEL_ESCAPES.get(ch, ch) for ch in str(text))


def generate_diagram(
    data: AnsibleData,
    layout: str = "LR",
    repo_path: str = "",
    options: DiagramOptions | None = None,
) -> str:
    """Generiert ein Mermaid-Diagramm aus AnsibleData."""
    if layout not in LAYOUTS:
        layout = "LR"
    builder = DiagramBuilder(
        lines=[f"graph {layout}"],
        options=options or DiagramOptions(),
        repo_path=repo_path,
        known_hosts={host for hosts in data.groups.values() for host in hosts},
        known_handlers=_known_handlers(data),
        handler_listen=data.handler_listen,
    )

    _render_inventory_section(data, builder)
    _render_playbooks_section(data, builder)
    _render_roles_section(data, builder)

    builder.lines.extend(builder.connections)
    builder.lines.extend(STYLES)
    _apply_classes(builder.lines, builder.nodes)

    return "\n".join(builder.lines)


# ============================================================
# Inventory
# ============================================================

def _group_node(group: str, builder: DiagramBuilder) -> str:
    group_id = builder.node_id("grp", group)
    builder.nodes.groups.add(group_id)
    builder.define(group_id, f'{group_id}[["fa:fa-layer-group {escape_label(group)}"]]')
    return group_id


def _host_node(host: str, builder: DiagramBuilder) -> str:
    host_id = builder.node_id("host", host)
    builder.nodes.hosts.add(host_id)
    builder.define(host_id, f'{host_id}(("fa:fa-server {escape_label(host)}"))')
    return host_id


def _is_plain_name(term: str) -> bool:
    return not _PATTERN_CHARS.search(term)


def _render_inventory_section(data: AnsibleData, builder: DiagramBuilder) -> None:
    """Rendert SPALTE 1: Inventory (Groups, Hierarchie, Hosts, Host-Patterns)."""
    builder.add_line('    subgraph inventory["Inventory"]')
    builder.add_line("    direction TB")

    for group, hosts in data.groups.items():
        group_id = _group_node(group, builder)
        if not builder.options.show_hosts:
            continue
        for host in hosts:
            host_id = _host_node(host, builder)
            builder.add_line(f"        {group_id} --- {host_id}")

    for parent, children in data.group_children.items():
        parent_id = _group_node(parent, builder)
        for child in children:
            builder.add_line(f"        {parent_id} --> {_group_node(child, builder)}")

    # Ziele aus hosts:-Patterns schon hier anlegen, damit auch unbekannte Gruppen
    # und Wildcard-Patterns in der Inventory-Spalte erscheinen.
    for pb_data in data.playbooks.values():
        for play in pb_data["plays"]:
            for pattern in play["host_patterns"]:
                _target_id(pattern, data, builder)

    builder.add_line("    end")


def _pattern_node(term: str, builder: DiagramBuilder) -> str:
    pattern_id = builder.node_id("pattern", term)
    builder.nodes.patterns.add(pattern_id)
    builder.define(pattern_id, f'{pattern_id}{{{{"fa:fa-filter {escape_label(term)}"}}}}')
    return pattern_id


def _target_id(pattern: HostPattern, data: AnsibleData, builder: DiagramBuilder) -> str:
    """Node-ID für einen Term aus hosts: (Gruppe, Host oder Pattern-Node)."""
    term = pattern["term"]
    if term in data.groups or term == "all":
        return _group_node(term, builder)
    if term in builder.known_hosts or term == "localhost":
        return _host_node(term, builder)
    if _is_plain_name(term):
        return _group_node(term, builder)
    return _pattern_node(term, builder)


# ============================================================
# Playbooks
# ============================================================

def _playbook_node(path: str, builder: DiagramBuilder, missing: bool = False) -> str:
    rel = builder.rel_path(path)
    pb_id = builder.node_id("pb", rel)
    builder.nodes.playbooks.add(pb_id)
    label = escape_label(rel)
    if missing:
        label += " (nicht gefunden)"
    builder.define(pb_id, f'{pb_id}["fa:fa-book {label}"]')
    return pb_id


def _render_playbooks_section(data: AnsibleData, builder: DiagramBuilder) -> None:
    """Rendert SPALTE 2: Playbooks (Plays, Roles-Verbindungen, Tasks, Handlers)."""
    builder.add_line('    subgraph playbooks_section["Playbooks"]')
    builder.add_line("    direction TB")

    for pb_path, pb_data in data.playbooks.items():
        pb_id = _playbook_node(pb_path, builder)

        for play in pb_data["plays"]:
            _render_play(play, pb_id, data, builder)

        for imp_path in pb_data["imported_playbooks"]:
            imp_id = _playbook_node(imp_path, builder, missing=imp_path not in data.playbooks)
            builder.add_connection(f'    {pb_id} -->|"imports"| {imp_id}')

    builder.add_line("    end")


def _render_play(play: PlayInfo, pb_id: str, data: AnsibleData, builder: DiagramBuilder) -> None:
    for pattern in play["host_patterns"]:
        target_id = _target_id(pattern, data, builder)
        label = _PATTERN_EDGE_LABELS.get(pattern["op"], "runs")
        arrow = "-.->" if pattern["op"] == "!" else "-->"
        builder.add_connection(f'    {target_id} {arrow}|"{label}"| {pb_id}')

    _add_tag_nodes(play, pb_id, builder)
    _add_become_node(play, pb_id, builder)

    for role_name in play["roles"]:
        role_id = builder.node_id("role", role_name)
        builder.add_connection(f'    {pb_id} ==>|"uses"| {role_id}')

    for task in play["tasks"]:
        _process_task(task, pb_id, builder)

    for handler_name in play["handlers"]:
        _handler_node(handler_name, builder)


def _handler_node(handler_name: str, builder: DiagramBuilder) -> str | None:
    if not builder.options.show_handlers:
        return None
    handler_id = builder.node_id("handler", handler_name)
    builder.nodes.handlers.add(handler_id)
    builder.define(handler_id, f'{handler_id}(["fa:fa-bell {escape_label(handler_name)}"])')
    return handler_id


def _known_handlers(data: AnsibleData) -> set[str]:
    names = {h for handlers in data.role_handlers.values() for h in handlers}
    for pb_data in data.playbooks.values():
        for play in pb_data["plays"]:
            names.update(play["handlers"])
    return names


def _notify_targets(name: str, builder: DiagramBuilder) -> list[str]:
    """Handler, die ein notify auslöst: per Name und/oder per listen-Topic.

    Unbekannte Namen werden trotzdem als Handler-Node gezeigt.
    """
    targets = [name] if name in builder.known_handlers else []
    targets.extend(h for h in builder.handler_listen.get(name, []) if h not in targets)
    return targets or [name]


# ============================================================
# Roles
# ============================================================

def _render_roles_section(data: AnsibleData, builder: DiagramBuilder) -> None:
    """Rendert SPALTE 3: Roles (Role-Nodes, Role-Tasks, Handler, Dependencies)."""
    builder.add_line('    subgraph roles_section["Roles"]')
    builder.add_line("    direction TB")

    for role_name in sorted(data.roles):
        role_id = builder.node_id("role", role_name)
        label = escape_label(role_name)
        if role_name in data.external_roles:
            label += " (extern)"
            builder.nodes.external_roles.add(role_id)
        elif role_name in data.missing_roles:
            label += " (nicht gefunden)"
            builder.nodes.external_roles.add(role_id)
        else:
            builder.nodes.roles.add(role_id)
        builder.define(role_id, f'{role_id}{{"fa:fa-cube {label}"}}')

        for task in data.role_tasks.get(role_name, []):
            _process_task(task, role_id, builder)

        for tasks_from, tasks in sorted(data.role_entry_points.get(role_name, {}).items()):
            ep_id = builder.node_id("inc", f"{role_name}:{tasks_from}")
            builder.nodes.includes.add(ep_id)
            builder.define(ep_id, f'{ep_id}[/"tasks_from: {escape_label(tasks_from)}"/]')
            builder.add_line(f"        {role_id} --> {ep_id}")
            for task in tasks:
                _process_task(task, ep_id, builder)

        for handler_name in data.role_handlers.get(role_name, []):
            _handler_node(handler_name, builder)

    for role_name, deps in sorted(data.role_dependencies.items()):
        role_id = builder.node_id("role", role_name)
        for dep in deps:
            builder.add_connection(f'    {role_id} -->|"depends"| {builder.node_id("role", dep)}')

    builder.add_line("    end")


# ============================================================
# Tasks
# ============================================================

def _build_task_label(task: TaskInfo, base_label: str) -> str:
    """Baut ein erweitertes Label mit when-Info. base_label ist bereits escaped."""
    parts = [base_label]
    when = task.get("when")
    if when:
        condition = " AND ".join(str(w) for w in when)
        parts.append(f"fa:fa-question when: {escape_label(condition)}")
    return "<br/>".join(parts)


def _add_tag_nodes(task: TaskInfo | PlayInfo, owner_id: str, builder: DiagramBuilder) -> None:
    """Erzeugt einen Tag-Node für einen Task/Block/Play."""
    tags = task.get("tags")
    if not tags or not builder.options.show_tags:
        return
    tag_label = ", ".join(str(t) for t in tags)
    tag_id = builder.next_node_id("tags")
    builder.nodes.tags.add(tag_id)
    builder.add_line(f'        {tag_id}>"fa:fa-tags {escape_label(tag_label)}"]')
    builder.add_line(f"        {owner_id} -.- {tag_id}")


def _add_become_node(task: TaskInfo | PlayInfo, owner_id: str, builder: DiagramBuilder) -> None:
    """Erzeugt einen Become-Node für einen Task/Block/Play."""
    if not task.get("become") or not builder.options.show_become:
        return
    become_user = task.get("become_user", "root")
    become_id = builder.next_node_id("become")
    builder.nodes.becomes.add(become_id)
    builder.add_line(f'        {become_id}(["fa:fa-key {escape_label(become_user)}"])')
    builder.add_line(f"        {owner_id} -.- {become_id}")


def _process_task(task: TaskInfo, parent_id: str, builder: DiagramBuilder) -> None:
    """Verarbeitet einen Task und fügt ihn zum Diagramm hinzu."""
    task_type = task.get("type", TaskType.TASK)
    show_tasks = builder.options.show_tasks

    if task_type == TaskType.ROLE:
        role_name = task.get("role_name")
        if role_name:
            builder.add_connection(f"    {parent_id} ==> {builder.node_id('role', role_name)}")
        return

    if task_type == TaskType.INCLUDE:
        include_file = task.get("include_file", "")
        if not show_tasks:
            for child in get_child_tasks(task):
                _process_task(child, parent_id, builder)
            return
        include_path = task.get("include_path")
        key = builder.rel_path(include_path) if include_path else f"{parent_id}:{include_file}"
        include_id = builder.node_id("inc", key)
        builder.nodes.includes.add(include_id)
        is_new = builder.define(
            include_id, f'{include_id}[/"{escape_label(os.path.basename(include_file))}"/]'
        )
        builder.add_line(f"        {parent_id} --> {include_id}")
        # Eingebundene Tasks nur beim ersten Vorkommen rendern
        if is_new:
            for child in get_child_tasks(task):
                _process_task(child, include_id, builder)
        return

    if task_type == TaskType.BLOCK:
        if not show_tasks:
            for child in get_child_tasks(task):
                _process_task(child, parent_id, builder)
            return
        block_id = builder.next_node_id("block")
        builder.nodes.tasks.add(block_id)
        builder.add_line(f'        {block_id}["{_build_task_label(task, escape_label(task["name"]))}"]')
        builder.add_line(f"        {parent_id} --> {block_id}")
        _add_tag_nodes(task, block_id, builder)
        _add_become_node(task, block_id, builder)
        for child in get_child_tasks(task):
            _process_task(child, block_id, builder)
        return

    if not show_tasks:
        return

    task_id = builder.next_node_id("task")
    builder.nodes.tasks.add(task_id)
    builder.add_line(f'        {task_id}["{_build_task_label(task, escape_label(task["name"]))}"]')
    builder.add_line(f"        {parent_id} --> {task_id}")
    _add_tag_nodes(task, task_id, builder)
    _add_become_node(task, task_id, builder)

    for notify_name in task.get("notify", []):
        for handler_name in _notify_targets(notify_name, builder):
            handler_id = _handler_node(handler_name, builder)
            if handler_id:
                builder.add_connection(f'    {task_id} -.->|"notifies"| {handler_id}')


def _apply_classes(lines: list[str], nodes: DiagramNodes) -> None:
    """Wendet CSS-Klassen auf die Nodes an (sortiert, damit die Ausgabe stabil ist)."""
    for attr, class_name in _CLASS_ASSIGNMENTS:
        ids = getattr(nodes, attr)
        if ids:
            lines.append(f'    class {",".join(sorted(ids))} {class_name}')
