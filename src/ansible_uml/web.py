"""Ansible UML Visualizer - FastAPI Web Application."""

import logging
import os
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI, Form, Request, Response
from fastapi.middleware.gzip import GZipMiddleware
from fastapi.responses import HTMLResponse, PlainTextResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from git.exc import GitCommandError

from ansible_uml.mermaid import DiagramOptions, generate_diagram
from ansible_uml.parser import parse_all
from ansible_uml.scanner import (
    RepoCache,
    find_inventories,
    find_playbooks,
    relative_paths,
    remove_stale_temp_dirs,
    resolve_repo,
    resolve_selection,
)

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)

LAYOUT_OPTIONS = [
    ("TD", "Vertikal (Top → Down)"),
    ("LR", "Horizontal (Left → Right)"),
    ("BT", "Vertikal (Bottom → Top)"),
    ("RL", "Horizontal (Right → Left)"),
]

FILTER_OPTIONS = [
    ("show_hosts", "Hosts"),
    ("show_tasks", "Tasks"),
    ("show_handlers", "Handler"),
    ("show_tags", "Tags"),
    ("show_become", "Become"),
]

TEMPLATE_DIR = os.path.join(os.path.dirname(__file__), "templates")
STATIC_DIR = os.path.join(os.path.dirname(__file__), "static")
LLMS_TXT = os.path.join(os.path.dirname(__file__), "llms.txt")


class RevalidatingStaticFiles(StaticFiles):
    """StaticFiles mit Cache-Control: no-cache: der Browser fragt per ETag nach, 304 wenn unverändert."""

    def file_response(self, *args, **kwargs) -> Response:
        response = super().file_response(*args, **kwargs)
        response.headers["Cache-Control"] = "no-cache"
        return response


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    remove_stale_temp_dirs()
    app.state.repo_cache = RepoCache()
    yield
    app.state.repo_cache.cleanup()


app = FastAPI(lifespan=lifespan)
# Komprimiert Antworten ab 1 KB (HTML, JS, CSS)
app.add_middleware(GZipMiddleware, minimum_size=1000)
app.mount("/static", RevalidatingStaticFiles(directory=STATIC_DIR), name="static")
templates = Jinja2Templates(directory=TEMPLATE_DIR)
templates.env.globals["layout_options"] = LAYOUT_OPTIONS
templates.env.globals["filter_options"] = FILTER_OPTIONS


def _cache(request: Request) -> RepoCache:
    return request.app.state.repo_cache


def _render(request: Request, **context: object) -> HTMLResponse:
    context.setdefault("options", DiagramOptions())
    context.setdefault("layout", "LR")
    context.setdefault("selected_inventories", [])
    context.setdefault("selected_playbooks", [])
    return templates.TemplateResponse(request, "index.html", context, headers={"Cache-Control": "no-cache"})


def _scan_context(repo_path: str) -> dict[str, object]:
    return {
        "repo_path": repo_path,
        "inventories": relative_paths(find_inventories(repo_path), repo_path),
        "playbooks": relative_paths(find_playbooks(repo_path), repo_path),
    }


# Browser fragen /favicon.ico auch ohne <link rel="icon"> ab
@app.get("/favicon.ico", include_in_schema=False)
def favicon() -> RedirectResponse:
    return RedirectResponse("/static/favicon.svg", status_code=301)


@app.get("/llms.txt", include_in_schema=False)
def llms_txt() -> PlainTextResponse:
    with open(LLMS_TXT, encoding="utf-8") as f:
        return PlainTextResponse(f.read(), media_type="text/plain; charset=utf-8")


@app.get("/", response_class=HTMLResponse)
def index(request: Request):
    """Startseite anzeigen."""
    return _render(request)


@app.post("/scan", response_class=HTMLResponse)
def scan_repo(request: Request, repo_input: str = Form(...), branch: str = Form("")):
    """Repository scannen und Inventories/Playbooks finden."""
    form = {"repo_input": repo_input, "branch": branch}
    try:
        repo_path = resolve_repo(repo_input, _cache(request), branch)
        context = _scan_context(repo_path)
    except GitCommandError as e:
        message = f"Git-Fehler: {e}"
        logger.error(message)
        return _render(request, error=message, **form)
    except Exception as e:  # noqa: BLE001 - render error page for any scan failure
        message = f"Fehler beim Scannen: {e}"
        logger.error(message)
        return _render(request, error=message, **form)

    logger.info(f"Gefundene Inventories: {context['inventories']}")
    logger.info(f"Gefundene Playbooks: {context['playbooks']}")
    if not context["inventories"] and not context["playbooks"]:
        context["error"] = "Keine Inventories oder Playbooks gefunden."
    return _render(request, **form, **context)


@app.post("/generate", response_class=HTMLResponse)
def generate_diagram_route(
    request: Request,
    repo_path: str = Form(...),
    repo_input: str = Form(""),
    branch: str = Form(""),
    inventory: list[str] = Form(default=[]),  # noqa: B008 - FastAPI Form() default pattern
    playbook: list[str] = Form(default=[]),  # noqa: B008 - FastAPI Form() default pattern
    layout: str = Form("LR"),
    show_hosts: bool = Form(False),
    show_tasks: bool = Form(False),
    show_handlers: bool = Form(False),
    show_tags: bool = Form(False),
    show_become: bool = Form(False),
):
    """Mermaid-Diagramm generieren."""
    if layout not in {value for value, _ in LAYOUT_OPTIONS}:
        layout = "LR"
    options = DiagramOptions(
        show_hosts=show_hosts,
        show_tasks=show_tasks,
        show_handlers=show_handlers,
        show_tags=show_tags,
        show_become=show_become,
    )
    form: dict[str, object] = {
        "repo_input": repo_input,
        "branch": branch,
        "layout": layout,
        "options": options,
        "selected_inventories": inventory,
        "selected_playbooks": playbook,
    }

    if not os.path.isdir(repo_path):
        if _cache(request).owns(repo_path):
            message = "Der Klon ist abgelaufen. Bitte das Repository neu scannen."
        else:
            message = f"Repository nicht gefunden: {repo_path}"
        return _render(request, error=message, **form)

    context = {**form, **_scan_context(repo_path)}
    if not inventory and not playbook:
        return _render(request, error="Bitte mindestens ein Inventory oder Playbook auswählen.", **context)

    try:
        ansible_data = parse_all(
            resolve_selection(inventory, repo_path),
            resolve_selection(playbook, repo_path),
            repo_path,
        )
        diagram = generate_diagram(ansible_data, layout, repo_path, options)
    except ValueError as e:
        logger.error(f"Parsing-Fehler: {e}")
        return _render(request, error=str(e), **context)
    except Exception as e:  # noqa: BLE001 - render error page for any generation failure
        logger.error(f"Fehler beim Generieren: {e}")
        return _render(request, error=f"Fehler beim Generieren: {e}", **context)

    logger.info(f"Generiertes Mermaid-Diagramm mit {len(diagram.splitlines())} Zeilen")
    return _render(request, diagram=diagram, **context)
