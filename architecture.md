# Architecture

This page describes how the code in `src/ansible_uml/` is split into modules, how a repository path turns into a Mermaid diagram, and where to change the code to support a new Ansible feature or diagram element.
It also lists which tests cover which module.

## Modules

| Module | Role |
|--------|------|
| `scanner.py` | Resolves the repo input (local path or Git URL), clones and caches Git repos, finds inventory and playbook files. |
| `config.py` | Reads `inventory` and `roles_path` from `[defaults]` in `<repo>/ansible.cfg`. |
| `parser.py` | Parses inventories, playbooks, task files and roles into the data model (`AnsibleData` and the `TypedDict`s). |
| `mermaid.py` | Renders `AnsibleData` into Mermaid flowchart text (`generate_diagram`). |
| `cli.py` | Command line entry point `ansible-uml`. |
| `web.py` | FastAPI app with the routes `/`, `/scan` and `/generate`. |
| `__main__.py` | Makes `python -m ansible_uml` call `cli.main`. |
| `templates/index.html` | Jinja2 template for the web UI. |
| `static/app.js`, `static/style.css` | Browser code for tabs, theme, rendering, zoom, download and copy. |

The `main.py` in the repo root starts the web app with uvicorn on `127.0.0.1:8200` with reload enabled. It is a shortcut for `uv run main.py` and contains no logic.

There is no separate model module. The data types live in `parser.py`, and `mermaid.py` imports them from there.

## Data flow

The CLI and the web app use the same pipeline:

```
repo input (path or URL)
  -> scanner.resolve_repo()            local directory or clone in RepoCache
  -> scanner.find_inventories()        list of inventory file paths
     scanner.find_playbooks()          list of playbook file paths
     (or scanner.resolve_selection()   for paths the user picked)
  -> parser.parse_all()                AnsibleData
  -> mermaid.generate_diagram()        Mermaid text ("graph LR" ...)
  -> CLI: stdout or -o file
     Web: index.html, rendered in the browser by mermaid.js
```

The two front ends differ in how they select files. The CLI uses every file the scanner finds unless `-i` or `-p` is given. The web app runs the scan in `/scan`, shows the relative paths as checkboxes, and passes the checked paths back to `/generate`, where `resolve_selection` joins them with the repo path again.

## Scanner and configuration

`resolve_repo` returns the absolute path for an existing local directory and raises `ValueError` for an existing path that is not a directory. Anything else counts as a Git URL and goes to `RepoCache.get`, after `validate_branch` has checked the branch name.

`clone_repo` runs `git clone --depth=1 --single-branch` through GitPython. It rejects unsafe protocols with `git.Git.check_unsafe_protocols`, kills the clone after `CLONE_TIMEOUT_SECONDS` (120) and sets `GIT_TERMINAL_PROMPT=0`, so Git never asks for credentials.

`RepoCache` keeps one clone per `(url, branch)` pair in a temporary base directory with the prefix `ansible_uml_`. The next `get` deletes entries that have not been used for `CACHE_TTL_SECONDS` (3600). `cleanup()` removes the whole base directory. The web app creates the cache in its lifespan handler, calls `remove_stale_temp_dirs()` at startup to delete leftovers from earlier runs, and calls `cleanup()` on shutdown. The CLI creates its own cache and cleans it up in a `finally` block.

`find_inventories` collects candidates from three sources, namely every file below a directory named `inventory` or `inventories`, the fixed root names in `ROOT_INVENTORY_NAMES`, and the `inventory` entries from `ansible.cfg` (a directory entry expands to all files below it). It then drops files below `group_vars`, `host_vars` or `.git`, files with a suffix other than none, `.yml`, `.yaml` or `.ini`, hidden files, executable files, files starting with `#!` and inventory plugin configs.

`find_playbooks` looks at `*.yml` and `*.yaml` below any `playbooks/` directory and in the repo root. It skips paths containing `roles`, `inventory`, `inventories` or one of the excluded parts above, and keeps a file only if `parser.is_playbook_content` accepts it. That function expects a non-empty list in which every entry is a dict with `hosts` or an `import_playbook` key.

`config.load_ansible_cfg` splits `inventory` at commas and `roles_path` at colons and resolves relative entries against the repo path. A missing or unreadable `ansible.cfg` yields an empty `AnsibleConfig`.

## Parser and data model

### Types

| Type | Kind | Content |
|------|------|---------|
| `TaskType` | `StrEnum` | `task`, `block`, `role`, `include` |
| `TaskInfo` | `TypedDict` | One task. Always `name` and `type`. Optional `module`, `when`, `tags`, `become`, `become_user`, `notify`, plus `block_tasks` for blocks, `role_name` and `tasks_from` for role includes, `include_file`, `include_path`, `included_tasks` and `recursive` for task includes. |
| `HostPattern` | `TypedDict` | One term from `hosts:` with operator `""`, `"!"` or `"&"`. |
| `PlayInfo` | `TypedDict` | Hosts, host patterns, roles, tasks, handler names, `listen` topics, `tasks_from` entry points of roles, optional `become`, `become_user`, `tags`. |
| `PlaybookInfo` | `TypedDict` | File name, path, plays, resolved paths of imported playbooks. |
| `Inventory` | dataclass | Groups with hosts and the parent/child hierarchy. `merge` combines several inventories without duplicates. |
| `AnsibleData` | dataclass | The complete result: groups, group children, playbooks by path, roles, role tasks, role entry points, role handlers, role dependencies, `listen` topics, external roles and missing roles. |
| `ParseContext` | frozen dataclass | Repo path, current file, extra search directories for relative includes, and the set of files on the current include path. |
| `RoleIndex` | class | Maps role names to directories. `roles_path` entries win over `roles/` directories found by walking the repo. |

`get_child_tasks` returns the nested tasks of a block or include. Both `mermaid.py` and the parser use it to walk the task tree.

### Parsing steps

`parse_all(inventory_paths, playbook_paths, repo_path)` runs in three phases:

1. **Inventories.** `parse_inventory` loads each file as YAML. The parser skips a dict with a `plugin` key, any other dict goes through `_parse_yaml_group` (recursive over `children`). Everything else, including text that is not valid YAML, goes to the INI parser `_parse_ini_text`. Both parsers expand host ranges with `expand_host_range`, which stops at `MAX_RANGE_HOSTS` (1000) and keeps the unexpanded name in that case.
2. **Playbooks.** `parse_playbook` turns each play into a `PlayInfo`. An `import_playbook` entry adds the resolved path to `imported_playbooks`, and `parse_all` queues that path once. Tasks from `pre_tasks`, `tasks` and `post_tasks` go through `extract_task_info`. Along the way `parse_all` collects all referenced roles, `tasks_from` entry points and `listen` topics.
3. **Roles.** `_load_roles` processes the collected roles as a work queue. For each role it loads `tasks/main.yml`, the `tasks_from` files requested for that role, `handlers/main.yml` and the dependencies in `meta/main.yml`. Roles referenced there (via `include_role`, `import_role` or dependencies) go into the queue. A role without a directory goes to `external_roles` if its name has at least two dots (`namespace.collection.role`), otherwise to `missing_roles`.

`extract_task_info` handles one task dict. It detects the module as the first key that is not in `TASK_KEYWORDS` and does not start with `with_`, or reads it from `action`/`local_action`. Then it checks, in this order, for `block` (with `rescue` and `always` flattened into `block_tasks`), for one of `INCLUDE_ROLE_KEYS` and for one of `INCLUDE_TASKS_KEYS`. The key tuples come from `_module_aliases`, which adds the `ansible.builtin.` and `ansible.legacy.` variants.

`resolve_include_path` resolves an include the way Ansible does. It looks first relative to the including file, then in the context's search directories (the playbook directory or the role's `tasks/` directory), then relative to the repo root. It does not resolve paths containing `{{`. If a file is already on the current include path, the task gets `recursive: True` and the parser does not descend again.

File read errors in `_read_text` become `ValueError` with the file name. Invalid YAML in a playbook raises `ValueError`, while invalid YAML in task, role or handler files only logs a warning and yields no tasks.

## Renderer

`generate_diagram(data, layout, repo_path, options)` creates a `DiagramBuilder` and writes the diagram in this order:

1. `graph <layout>` with one of `LAYOUTS` (`TD`, `LR`, `BT`, `RL`). Unknown values fall back to `LR`.
2. Subgraph "Inventory": group nodes, host nodes, parent/child edges and the targets of all host patterns.
3. Subgraph "Playbooks": playbook nodes, host pattern edges (`runs`, `runs (intersect)`, `excluded`), tag and become nodes of plays, `uses` edges to roles, play tasks, play handlers and `imports` edges.
4. Subgraph "Roles": role nodes (marked `(extern)` or `(nicht gefunden)`), role tasks, `tasks_from` entry points, role handlers and `depends` edges.
5. All collected cross-subgraph edges, then the `classDef` lines from `STYLES`, then one `class` line per node type.

`DiagramBuilder` provides the shared state:

- `node_id(kind, key)` returns a stable ID for named objects such as groups, hosts, roles and handlers. It sanitises the key and appends `_2`, `_3` and so on if two keys sanitise to the same ID.
- `next_node_id(kind)` returns a running ID for unnamed nodes such as tasks, blocks, tag and become nodes.
- `define` writes a node definition only once, `add_connection` writes each edge only once.
- `nodes` (`DiagramNodes`) collects the IDs per node type for the final `class` lines.

`_process_task` renders one `TaskInfo`. Role tasks become a `==>` edge to the role node. Includes become a trapezoid node, and the renderer draws their child tasks only the first time the include appears. Blocks and plain tasks get a node with an optional `when:` line, tag and become nodes, and `notifies` edges to handlers. `_notify_targets` resolves a `notify` name to the handler with that name and to all handlers listening on that topic. With `show_tasks` off, blocks and includes pass their children through so that role edges stay visible.

`DiagramOptions` holds five switches (`show_hosts`, `show_tasks`, `show_handlers`, `show_tags`, `show_become`). All labels go through `escape_label`, which replaces `#`, `"`, `<`, `>` and the backtick with Mermaid entity codes.

## Front ends

`cli.main` builds the argument parser, resolves the repo, selects files, calls `parse_all` and `generate_diagram`, and writes the result to stdout or to the file given with `-o`. Any exception becomes `Fehler: ...` on stderr with exit code 1. The same exit code applies if neither inventories nor playbooks are found.

`web.py` renders `index.html` for every route. `/scan` shows the found files or an error message. `/generate` validates the layout, checks whether the repo path still exists (and reports an expired clone if the path belongs to the cache), requires at least one selected file and puts the diagram into the `data-diagram` attribute of `#mermaid-container`. Scan and generation errors appear as a message on the page, not as an HTTP error status.

In the browser, `app.js` renders the source with mermaid.js (`securityLevel: "strict"`) and adds zoom and pan with svg-pan-zoom. It exports SVG directly and PNG via html-to-image. Changing the orientation rewrites the `graph` line on the client without a new request. The template loads mermaid.js, svg-pan-zoom, html-to-image and Font Awesome from `static/vendor/`. `vendorupdate.sh` refreshes them from jsDelivr (hash-checked) and records the versions in `static/vendor/VERSIONS`.

## Extension points

### Supporting a new task keyword

Example: show `delegate_to` on tasks.

1. Add an optional field to `TaskInfo` in `parser.py`.
2. Fill it in `extract_task_info`.
3. Render it in `mermaid.py`, either as part of the label in `_build_task_label` or as a separate node like `_add_become_node`.
4. For a separate node type, add a field to `DiagramNodes`, a `classDef` line to `STYLES` and an entry to `_CLASS_ASSIGNMENTS`.
5. If the node type should be switchable, add a flag to `DiagramOptions`, a `(name, label)` pair to `FILTER_OPTIONS` and a `Form` parameter to `generate_diagram_route` in `web.py`, and the name to the `--no-...` loop in `cli.build_parser`. The template builds its checkboxes from `FILTER_OPTIONS`.

The keyword also has to be in `TASK_KEYWORDS`, otherwise `_detect_module` may report it as the module name of an unnamed task.

### Supporting a new include or import module

Add the short name to the matching `_module_aliases(...)` call (`INCLUDE_TASKS_KEYS`, `INCLUDE_ROLE_KEYS` or `IMPORT_PLAYBOOK_KEYS`). The FQCN variants follow automatically. A module with a new kind of child content needs a new `TaskType`, a branch in `extract_task_info`, a branch in `get_child_tasks` if it has children, and a branch in `_process_task`.

### Supporting a new role source

`RoleIndex` decides where roles are found. A new source, for example a `requirements.yml` path, goes into `RoleIndex.__init__` before or after the existing sources, depending on its priority. `_add_roles_dir` keeps the first directory registered for a role name.

### Finding more inventories or playbooks

The file discovery lives in `scanner.py`. The constants `INVENTORY_DIR_NAMES`, `ROOT_INVENTORY_NAMES`, `INVENTORY_SUFFIXES` and `EXCLUDED_PARTS` cover most changes. Parsing a new inventory format means a new branch in `parser.parse_inventory`, which currently only distinguishes YAML dict and INI.

### Changing the diagram layout

Section order, subgraph names and edge styles are in the three `_render_*_section` functions and `_render_play`. Colours are in `STYLES`. The frontend adjusts subgraph colours for the dark theme in `applyTheme` in `app.js`.

## Tests

The tests live in `tests/` and use pytest. `conftest.py` provides the fixture `sample_repo`, a copy of `tests/fixtures/sample_repo` in a temporary directory, so tests may modify it.

| File | Covers |
|------|--------|
| `test_parser.py` | YAML and INI inventory parsing, `extract_task_info`, included tasks, role tasks and dependencies, `parse_playbook`, role collection, `parse_all`. |
| `test_mermaid.py` | `sanitize`, `escape_label`, `_process_task`, task labels, tag and become nodes, class lines, `generate_diagram`. |
| `test_scanner.py` | Inventory and playbook discovery, `ansible.cfg`, branch validation, `resolve_repo`, `RepoCache`, stale temp directories, `resolve_selection`. |
| `test_web.py` | All routes through FastAPI's test client, including filters, invalid layout, expired clone, invalid YAML, static files and cache cleanup on shutdown. |
| `test_regressions.py` | Fixed bugs, e.g. child groups keeping their hosts, host ranges, inventory plugins, file errors, FQCN modules, unnamed tasks, host patterns, playbook detection and node ID collisions. |
| `test_e2e.py` | The full pipeline on the sample repo, deterministic output, the CLI, and a rendering check with mermaid-cli. |

The mermaid-cli test runs only if `mmdc` is on the `PATH` or the environment variable `MMDC` points to it. CI (`.github/workflows/ci.yml`) installs `@mermaid-js/mermaid-cli`, runs ruff, pyright and pytest, and uploads the diagram of the sample repo as the artifact `sample-diagram`.

```sh
uv run ruff check .
uv run pyright
uv run pytest
```

A new Ansible feature usually needs a parser test in `test_parser.py`, a rendering test in `test_mermaid.py`, and an example in `tests/fixtures/sample_repo` with an assertion in `test_e2e.py`.
