"""Ansible UML Visualizer - FastAPI Web Application."""

import glob
import logging
import os
import shutil
import tempfile

import git
from fastapi import FastAPI, Form, Request
from fastapi.responses import HTMLResponse
from fastapi.templating import Jinja2Templates
from git.exc import GitCommandError

from ansible_parser import parse_all
from mermaid_generator import generate_diagram

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)

LAYOUT_OPTIONS = [
    ("TD", "Vertikal (Top → Down)"),
    ("LR", "Horizontal (Left → Right)"),
    ("BT", "Vertikal (Bottom → Top)"),
    ("RL", "Horizontal (Right → Left)"),
]

app = FastAPI()
templates = Jinja2Templates(directory="templates")
templates.env.globals["layout_options"] = LAYOUT_OPTIONS


@app.get("/", response_class=HTMLResponse)
async def index(request: Request):
    """Startseite anzeigen."""
    return templates.TemplateResponse(request, "index.html")


def _resolve_repo(repo_input: str) -> tuple[str, str | None]:
    """Löst repo_input zu einem lokalen Pfad auf; klont bei Bedarf.

    Gibt (repo_path, temp_dir) zurück, wobei temp_dir None ist, wenn kein
    Klon angelegt wurde. Räumt einen angelegten Klon bei Fehlschlag selbst auf.
    """
    if os.path.exists(repo_input):
        return os.path.abspath(repo_input), None

    temp_dir = tempfile.mkdtemp()
    try:
        repo = git.Repo.clone_from(repo_input, temp_dir)
        try:
            repo.git.checkout("main")
        except GitCommandError:
            repo.git.checkout("master")
    except Exception:
        shutil.rmtree(temp_dir, ignore_errors=True)
        raise

    return temp_dir, temp_dir


def _find_inventories(repo_path: str) -> list[str]:
    """Sucht Inventory-Dateien im Repo (mehrere Patterns + Root-Hosts-Dateien)."""
    inventory_patterns = [
        f"{repo_path}/**/inventory/*",
        f"{repo_path}/**/inventories/*",
        f"{repo_path}/**/inventory/**/*",
        f"{repo_path}/**/inventories/**/*",
    ]
    inventories = set()
    for pattern in inventory_patterns:
        for f in glob.glob(pattern, recursive=True):
            if os.path.isfile(f) and '/group_vars/' not in f and '/host_vars/' not in f:
                inventories.add(f)

    for name in ["hosts", "hosts.yml", "hosts.yaml", "hosts.ini"]:
        path = os.path.join(repo_path, name)
        if os.path.isfile(path):
            inventories.add(path)

    return sorted(inventories)


def _find_playbooks(repo_path: str) -> list[str]:
    """Sucht Playbook-Dateien im Repo (mehrere Patterns, inkl. .yaml und Root)."""
    playbook_patterns = [
        f"{repo_path}/**/playbooks/*.yml",
        f"{repo_path}/**/playbooks/*.yaml",
        f"{repo_path}/*.yml",
        f"{repo_path}/*.yaml",
    ]
    playbooks = []
    seen = set()
    for pattern in playbook_patterns:
        for f in glob.glob(pattern, recursive=True):
            if f in seen:
                continue
            if '/inventory/' in f or '/inventories/' in f or '/roles/' in f:
                continue
            seen.add(f)
            try:
                with open(f, encoding="utf-8") as file:
                    content = file.read()
                    if "hosts:" in content or "import_playbook:" in content:
                        playbooks.append(f)
            except (OSError, UnicodeDecodeError) as e:
                logger.warning(f"Konnte Datei nicht lesen: {f} - {e}")

    return playbooks


@app.post("/scan", response_class=HTMLResponse)
async def scan_repo(request: Request, repo_input: str = Form(...)):
    """Repository scannen und Inventories/Playbooks finden."""
    temp_dir = None
    try:
        repo_path, temp_dir = _resolve_repo(repo_input)

        inventories = _find_inventories(repo_path)
        playbooks = _find_playbooks(repo_path)

        logger.info(f"Gefundene Inventories: {inventories}")
        logger.info(f"Gefundene Playbooks: {playbooks}")

        return templates.TemplateResponse(request, "index.html", {
            "inventories": inventories,
            "playbooks": playbooks,
            "repo_path": repo_path
        })
    except Exception as e:  # noqa: BLE001 - render error page for any scan failure
        if temp_dir and os.path.exists(temp_dir):
            shutil.rmtree(temp_dir)
        if isinstance(e, GitCommandError):
            message = f"Git-Fehler: {e}"
        else:
            message = f"Fehler beim Scannen: {e}"
        logger.error(message)
        return templates.TemplateResponse(request, "index.html", {"error": message})


@app.post("/generate", response_class=HTMLResponse)
async def generate_diagram_route(
    request: Request,
    repo_path: str = Form(...),
    inventory: list[str] = Form(...),  # noqa: B008 - FastAPI Form() default pattern
    playbook: list[str] = Form(...),  # noqa: B008 - FastAPI Form() default pattern
    layout: str = Form("LR")
):
    """Mermaid-Diagramm generieren."""
    if layout not in {value for value, _ in LAYOUT_OPTIONS}:
        layout = "LR"

    try:
        # Ansible-Daten parsen
        ansible_data = parse_all(inventory, playbook, repo_path)

        # Mermaid-Diagramm generieren
        diagram = generate_diagram(ansible_data, layout, repo_path)

        logger.info(f"Generiertes Mermaid-Diagramm mit {len(diagram.splitlines())} Zeilen")

        return templates.TemplateResponse(request, "index.html", {
            "diagram": diagram,
            "repo_path": repo_path,
            "layout": layout
        })
    except ValueError as e:
        logger.error(f"Parsing-Fehler: {e}")
        return templates.TemplateResponse(request, "index.html", {
            "error": str(e),
            "repo_path": repo_path
        })
    except Exception as e:  # noqa: BLE001 - render error page for any generation failure
        logger.error(f"Fehler beim Generieren: {e}")
        return templates.TemplateResponse(request, "index.html", {
            "error": f"Fehler beim Generieren: {e}",
            "repo_path": repo_path
        })
