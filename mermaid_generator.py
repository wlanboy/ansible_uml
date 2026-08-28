"""Mermaid Generator Module - Erzeugt Mermaid-Diagramme aus Ansible-Daten."""

import logging
import os
import re
from dataclasses import dataclass, field

from ansible_parser import AnsibleData, TaskType, get_child_tasks

logger = logging.getLogger(__name__)


# Styles für verschiedene Node-Typen
STYLES = [
    "classDef groupClass fill:#e1f5fe,stroke:#01579b,stroke-width:2px",
    "classDef hostClass fill:#fff3e0,stroke:#e65100,stroke-width:1px",
    "classDef playbookClass fill:#e8f5e9,stroke:#1b5e20,stroke-width:3px",
    "classDef roleClass fill:#f3e5f5,stroke:#4a148c,stroke-width:2px",
    "classDef taskClass fill:#fafafa,stroke:#616161,stroke-width:1px",
    "classDef handlerClass fill:#fff8e1,stroke:#ff6f00,stroke-width:1px,stroke-dasharray: 5 5",
    "classDef includeClass fill:#e0f2f1,stroke:#00695c,stroke-width:1px",
    "classDef tagClass fill:#e8eaf6,stroke:#283593,stroke-width:1px,stroke-dasharray: 3 3",
    "classDef becomeClass fill:#fce4ec,stroke:#b71c1c,stroke-width:1px,stroke-dasharray: 3 3",
]


@dataclass
class DiagramNodes:
    """Container für gesammelte Diagram-Nodes."""
    groups: set = field(default_factory=set)
    hosts: set = field(default_factory=set)
    playbooks: list = field(default_factory=list)
    roles: set = field(default_factory=set)
    tasks: list = field(default_factory=list)
    handlers: set = field(default_factory=set)
    includes: set = field(default_factory=set)
    tags: set = field(default_factory=set)
    becomes: set = field(default_factory=set)


@dataclass
class DiagramBuilder:
    """Sammelt Zeilen, Nodes und Verbindungen während der Diagramm-Erzeugung."""
    lines: list = field(default_factory=list)
    connections: list = field(default_factory=list)
    nodes: DiagramNodes = field(default_factory=DiagramNodes)
    task_counter: int = 0

    def add_line(self, line: str) -> None:
        self.lines.append(line)

    def add_connection(self, connection: str) -> None:
        self.connections.append(connection)

    def next_node_id(self, prefix: str, kind: str = "task") -> str:
        """Erzeugt eine fortlaufend nummerierte Node-ID (z. B. parent_task_3)."""
        node_id = f"{prefix}_{kind}_{self.task_counter}"
        self.task_counter += 1
        return node_id


def sanitize(text: str) -> str:
    """Bereinigt Text für Mermaid-Node-IDs."""
    text = text.strip()
    text = re.sub(r'[^\w\-]', '_', text)
    text = re.sub(r'__+', '_', text)
    if re.match(r'^\d', text):
        text = f"id_{text}"
    return text


def escape_label(text: object) -> str:
    """Escaped Anführungszeichen in Labels."""
    return str(text).replace('"', "'")


def generate_diagram(data: AnsibleData, layout: str = "LR", repo_path: str = "") -> str:
    """Generiert ein Mermaid-Diagramm aus AnsibleData."""
    builder = DiagramBuilder(lines=[f"graph {layout}"])

    _render_inventory_section(data, builder)
    _render_playbooks_section(data, builder)
    _render_roles_section(data, builder)

    # Verbindungen hinzufügen
    builder.lines.extend(builder.connections)

    # Styling
    builder.lines.extend(STYLES)

    # Klassen zuweisen
    _apply_classes(builder.lines, builder.nodes)

    return "\n".join(builder.lines)


def _render_inventory_section(data: AnsibleData, builder: DiagramBuilder) -> None:
    """Rendert SPALTE 1: Inventory (Groups/Hosts)."""
    builder.add_line('    subgraph inventory["Inventory"]')
    builder.add_line('    direction TB')

    for group, hosts in data.groups.items():
        group_id = sanitize(group)
        builder.nodes.groups.add(group_id)
        builder.add_line(f'        {group_id}[["fa:fa-layer-group {group}"]]')

        for host in hosts:
            host_id = sanitize(host)
            builder.nodes.hosts.add(host_id)
            builder.add_line(f'        {host_id}(("fa:fa-server {host}"))')
            builder.add_line(f'        {group_id} --- {host_id}')

    builder.add_line('    end')


def _render_playbooks_section(data: AnsibleData, builder: DiagramBuilder) -> None:
    """Rendert SPALTE 2: Playbooks (Plays, Roles-Verbindungen, Tasks, Handlers)."""
    builder.add_line('    subgraph playbooks_section["Playbooks"]')
    builder.add_line('    direction TB')

    for pb_path, pb_data in data.playbooks.items():
        pb_name = pb_data["name"]
        pb_id = sanitize(pb_name)
        builder.nodes.playbooks.append(pb_id)
        builder.add_line(f'        {pb_id}["fa:fa-book {pb_name}"]')

        for play in pb_data["plays"]:
            hosts_target = play.get("hosts")
            if hosts_target:
                group_id = sanitize(str(hosts_target))
                builder.add_connection(f'    {group_id} -->|"runs"| {pb_id}')

            # Play-Level Tags/Become als eigene Nodes
            _add_tag_nodes(play, pb_id, builder)
            _add_become_node(play, pb_id, builder)

            # Roles verbinden
            for role_name in play["roles"]:
                role_id = sanitize(f"role_{role_name}")
                builder.nodes.roles.add(role_id)
                builder.add_connection(f'    {pb_id} ==>|"uses"| {role_id}')

            # Tasks verarbeiten
            for task in play["tasks"]:
                _process_task(task, pb_id, builder)

            # Handlers (nur Node-Erstellung, Verbindungen kommen über notify)
            for handler_name in play["handlers"]:
                handler_id = sanitize(f"handler_{handler_name}")
                if handler_id not in builder.nodes.handlers:
                    builder.nodes.handlers.add(handler_id)
                    label = escape_label(handler_name)
                    builder.add_line(f'        {handler_id}(["fa:fa-bell {label}"])')

        # import_playbook-Verbindungen
        for imp_path in pb_data.get("imported_playbooks", []):
            imp_name = os.path.basename(imp_path)
            imp_id = sanitize(imp_name)
            builder.add_connection(f'    {pb_id} -->|"imports"| {imp_id}')

    builder.add_line('    end')


def _render_roles_section(data: AnsibleData, builder: DiagramBuilder) -> None:
    """Rendert SPALTE 3: Roles (Role-Nodes, Role-Tasks, Dependencies)."""
    builder.add_line('    subgraph roles_section["Roles"]')
    builder.add_line('    direction TB')

    for role_name in data.roles:
        role_id = sanitize(f"role_{role_name}")
        builder.nodes.roles.add(role_id)
        builder.add_line(f'        {role_id}{{"fa:fa-cube {role_name}"}}')

        # Role-Tasks
        for rt in data.role_tasks.get(role_name, []):
            if not isinstance(rt, dict):
                continue
            fallback_name = f"task_{builder.task_counter}"
            rt_task_id = builder.next_node_id(role_id, "task")
            label = escape_label(rt.get("name", fallback_name))
            builder.nodes.tasks.append(rt_task_id)
            builder.add_line(f'        {rt_task_id}["{label}"]')
            builder.add_line(f'        {role_id} --> {rt_task_id}')

    # Role-Dependencies
    for role_name, deps in data.role_dependencies.items():
        role_id = sanitize(f"role_{role_name}")
        for dep in deps:
            dep_id = sanitize(f"role_{dep}")
            builder.add_connection(f'    {role_id} -->|"depends"| {dep_id}')

    builder.add_line('    end')


def _build_task_label(task: dict, base_label: str) -> str:
    """Baut ein erweitertes Label mit when-Info."""
    parts = [base_label]

    when = task.get("when")
    if when:
        condition = " AND ".join(str(w) for w in when)
        parts.append(f"fa:fa-question when: {escape_label(condition)}")

    return "<br/>".join(parts)


def _add_tag_nodes(task: dict, owner_id: str, builder: DiagramBuilder) -> None:
    """Erzeugt eigene Tag-Nodes für einen Task/Block."""
    tags = task.get("tags")
    if not tags:
        return
    tag_label = ", ".join(str(t) for t in tags)
    tag_id = f"{owner_id}_tags"
    builder.nodes.tags.add(tag_id)
    builder.add_line(f'        {tag_id}>"fa:fa-tags {escape_label(tag_label)}"]')
    builder.add_line(f'        {owner_id} -.- {tag_id}')


def _add_become_node(task: dict, owner_id: str, builder: DiagramBuilder) -> None:
    """Erzeugt einen eigenen Become-Node für einen Task/Block."""
    if not task.get("become"):
        return
    become_user = task.get("become_user", "root")
    become_id = f"{owner_id}_become"
    builder.nodes.becomes.add(become_id)
    builder.add_line(f'        {become_id}(["fa:fa-key {escape_label(become_user)}"])')
    builder.add_line(f'        {owner_id} -.- {become_id}')


def _process_task(task: dict, parent_id: str, builder: DiagramBuilder) -> None:
    """Verarbeitet einen Task und fügt ihn zum Diagramm hinzu."""
    task_number = builder.task_counter
    task_id = builder.next_node_id(parent_id, "task")
    label = escape_label(task.get("name", f"task_{task_number}"))

    task_type = task.get("type", TaskType.TASK)

    if task_type == TaskType.ROLE:
        role_name = task.get("role_name")
        if role_name:
            role_id = sanitize(f"role_{role_name}")
            builder.nodes.roles.add(role_id)
            builder.add_connection(f'    {parent_id} ==> {role_id}')
        return

    if task_type == TaskType.INCLUDE:
        include_file = task.get("include_file", "")
        include_id = sanitize(f"include_{os.path.basename(include_file)}")
        builder.nodes.includes.add(include_id)
        builder.add_line(f'        {include_id}[/"{os.path.basename(include_file)}"/]')
        builder.add_line(f'        {parent_id} --> {include_id}')

        # Eingebundene Tasks verarbeiten
        for included_task in get_child_tasks(task):
            _process_task(included_task, include_id, builder)
        return

    if task_type == TaskType.BLOCK:
        block_id = f"{parent_id}_block_{task_number}"
        block_label = _build_task_label(task, label)
        builder.nodes.tasks.append(block_id)
        builder.add_line(f'        {block_id}["{block_label}"]')
        builder.add_line(f'        {parent_id} --> {block_id}')
        _add_tag_nodes(task, block_id, builder)
        _add_become_node(task, block_id, builder)
        for bt in get_child_tasks(task):
            _process_task(bt, block_id, builder)
        return

    # Normaler Task
    full_label = _build_task_label(task, label)
    builder.nodes.tasks.append(task_id)
    builder.add_line(f'        {task_id}["{full_label}"]')
    builder.add_line(f'        {parent_id} --> {task_id}')
    _add_tag_nodes(task, task_id, builder)
    _add_become_node(task, task_id, builder)

    # Notify-Verbindungen
    for handler_name in task.get("notify", []):
        handler_id = sanitize(f"handler_{handler_name}")
        if handler_id not in builder.nodes.handlers:
            builder.nodes.handlers.add(handler_id)
            builder.add_line(f'        {handler_id}(["fa:fa-bell {escape_label(handler_name)}"])')
        builder.add_connection(f'    {task_id} -.->|"notifies"| {handler_id}')


def _apply_classes(lines: list, nodes: DiagramNodes) -> None:
    """Wendet CSS-Klassen auf die Nodes an."""
    if nodes.groups:
        lines.append(f'    class {",".join(nodes.groups)} groupClass')
    if nodes.hosts:
        lines.append(f'    class {",".join(nodes.hosts)} hostClass')
    if nodes.playbooks:
        lines.append(f'    class {",".join(nodes.playbooks)} playbookClass')
    if nodes.roles:
        lines.append(f'    class {",".join(nodes.roles)} roleClass')
    if nodes.tasks:
        lines.append(f'    class {",".join(nodes.tasks)} taskClass')
    if nodes.handlers:
        lines.append(f'    class {",".join(nodes.handlers)} handlerClass')
    if nodes.includes:
        lines.append(f'    class {",".join(nodes.includes)} includeClass')
    if nodes.tags:
        lines.append(f'    class {",".join(nodes.tags)} tagClass')
    if nodes.becomes:
        lines.append(f'    class {",".join(nodes.becomes)} becomeClass')
