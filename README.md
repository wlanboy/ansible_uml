# Ansible UML Visualizer

Scans an Ansible repository (local path or Git URL) and draws its inventories, playbooks and roles as a Mermaid diagram. It runs as a small FastAPI web app or as a command-line tool.

![Example Screenshot](screenshots/mermaid.png)

## Quickstart

The project uses [uv](https://docs.astral.sh/uv/). `uv sync` creates `.venv` and installs the package with its dev dependencies.

```sh
uv sync
uv run uvicorn ansible_uml.web:app --reload --port 8000
```

Open http://127.0.0.1:8000, enter a Git URL or a local path and click "Scan starten". Then pick inventories and playbooks, choose what to show and click "Diagramm erstellen". The diagram supports zoom and pan. You can download it as SVG or PNG, or copy the Mermaid source.

`GET /llms.txt` returns a plain-text description of the web routes and the CLI for LLMs.

### Command line

```sh
uv run ansible-uml path/to/repo -o diagram.mmd
uv run ansible-uml https://github.com/org/repo.git -b develop -p playbooks/site.yml --no-tasks
```

Without `-i`/`-p` the CLI uses every inventory and playbook it finds. `--no-hosts`, `--no-tasks`, `--no-handlers`, `--no-tags` and `--no-become` hide node types. `python -m ansible_uml` works as well.

## What it finds

Inventories:

- every file below an `inventory/` or `inventories/` directory, at any depth
- `hosts`, `hosts.yml`, `hosts.ini`, `inventory.yml` and `inventory.ini` in the repo root
- the `inventory` entry from `ansible.cfg`

The scanner skips `group_vars/` and `host_vars/`, files with other extensions (README, `.py`, `.json`), executable files and files starting with `#!`. Ansible treats the last two as dynamic inventory scripts. It also skips inventory plugin configs, which are YAML files with a `plugin:` key.

Playbooks are YAML files in any `playbooks/` directory (recursively) or in the repo root whose content is a list of plays. Files under `roles/` and inventory directories don't count.

Roles come from `roles_path` in `ansible.cfg` first, then from any `roles/` directory in the repo.

## Supported Ansible features

- YAML and INI inventories, including `children`, `[group:children]`, hosts outside any section (`ungrouped`) and host ranges like `web[01:10]` or `db-[a:f]`
- host patterns in `hosts:` such as `web:db`, `web,db`, lists, `&prod` (drawn as "runs (intersect)") and `!staging` (drawn as "excluded"). Wildcards and Jinja expressions become a separate pattern node.
- `import_playbook`, `include_tasks`, `import_tasks`, the old `include`, `include_role` and `import_role`, both as short names and as `ansible.builtin.*` / `ansible.legacy.*`
- `block`/`rescue`/`always`, `when`, `tags`, `become`/`become_user`
- handlers in plays and roles, `notify` by name or by `listen` topic
- role tasks (including blocks and includes), role handlers, `meta/main.yml` dependencies and `tasks_from`
- collection roles (`namespace.collection.role`), shown as external

Unnamed tasks show their module name, as Ansible does.

## Known limits

- Variables are not evaluated. A Jinja expression in `hosts:` or in an include path stays unresolved.
- Inventory plugins and dynamic inventory scripts are skipped, not executed.
- Roles from collections or Galaxy that aren't checked into the repo show up as external or "nicht gefunden" without tasks.
- `listen` topics are resolved across all plays, not per play.

## Development

[architecture.md](architecture.md) describes the modules, the data flow from scanner to Mermaid output, the extension points and the test layout.

```sh
uv run ruff check .
uv run pyright
uv run pytest
```

`tests/fixtures/sample_repo` is a small Ansible repo covering the features above. The end-to-end tests render its diagram with [mermaid-cli](https://github.com/mermaid-js/mermaid-cli) when `mmdc` is on the `PATH` or `MMDC` points to it. Without it they skip that check. CI installs mermaid-cli and runs all checks on every push and pull request.

`requirements.txt` is generated from `pyproject.toml`:

```sh
uv pip compile pyproject.toml -o requirements.txt
```

Cloned repositories are shallow (`--depth=1`), time out after 120 seconds and never prompt for credentials. The web app keeps a clone for an hour and deletes all clones on shutdown.

The web app reads any local path you enter. Run it on localhost or behind authentication.
