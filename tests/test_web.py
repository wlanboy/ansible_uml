"""Tests für die FastAPI-Routen."""

import os
import re

import pytest
from fastapi.testclient import TestClient

from ansible_uml.web import app


@pytest.fixture
def client():
    with TestClient(app) as c:
        yield c


def _generate(client, repo, **extra):
    data = {
        "repo_path": repo,
        "repo_input": repo,
        "inventory": ["inventory/production.yml"],
        "playbook": ["playbooks/web.yml"],
        "layout": "TD",
        "show_hosts": "true",
        "show_tasks": "true",
        "show_handlers": "true",
        "show_tags": "true",
        "show_become": "true",
    }
    data.update(extra)
    return client.post("/generate", data=data)


def test_index(client):
    response = client.get("/")
    assert response.status_code == 200
    assert "Scan starten" in response.text


def test_llms_txt(client):
    response = client.get("/llms.txt")
    assert response.status_code == 200
    assert response.headers["content-type"] == "text/plain; charset=utf-8"
    assert response.text.startswith("# Ansible UML Visualizer\n")
    assert "POST /generate" in response.text


def test_scan_lists_relative_paths(client, sample_repo):
    response = client.post("/scan", data={"repo_input": sample_repo})
    assert response.status_code == 200
    assert 'value="inventory/production.yml"' in response.text
    assert 'value="playbooks/web.yml"' in response.text
    # Eingabe bleibt vorbelegt
    assert f'value="{sample_repo}"' in response.text


def test_scan_unknown_repo_shows_error(client, tmp_path):
    response = client.post("/scan", data={"repo_input": f"file://{tmp_path}/missing"})
    assert response.status_code == 200
    assert "Git-Fehler" in response.text


def test_scan_empty_repo(client, tmp_path):
    response = client.post("/scan", data={"repo_input": str(tmp_path)})
    assert "Keine Inventories oder Playbooks gefunden" in response.text


def test_generate_renders_diagram_and_keeps_selection(client, sample_repo):
    response = _generate(client, sample_repo)
    assert response.status_code == 200
    assert 'id="mermaid-container"' in response.text
    assert "graph TD" in response.text
    # Auswahl bleibt erhalten und angehakt
    assert re.search(r'value="playbooks/web.yml"\s+checked', response.text)
    assert re.search(r'value="playbooks/site.yml"\s+>', response.text)
    assert re.search(r'<option value="TD" selected>', response.text)


def test_generate_without_selection_is_no_422(client, sample_repo):
    response = client.post("/generate", data={"repo_path": sample_repo})
    assert response.status_code == 200
    assert "mindestens ein Inventory oder Playbook" in response.text


def test_generate_playbook_only(client, sample_repo):
    response = _generate(client, sample_repo, inventory=[])
    assert 'id="mermaid-container"' in response.text


def test_generate_invalid_layout_falls_back(client, sample_repo):
    response = _generate(client, sample_repo, layout="XX")
    assert "graph LR" in response.text


def test_generate_filters(client, sample_repo):
    response = client.post("/generate", data={
        "repo_path": sample_repo,
        "inventory": ["inventory/production.yml"],
        "playbook": ["playbooks/web.yml"],
    })
    # alle Filter abgewählt: keine Hosts, Tasks, Tags
    assert "fa:fa-server" not in response.text
    assert "fa:fa-tags" not in response.text
    assert "Common task" not in response.text


def test_generate_expired_clone(client):
    cache_dir = client.app.state.repo_cache.base_dir
    response = client.post("/generate", data={
        "repo_path": os.path.join(cache_dir, "gone"),
        "playbook": ["x.yml"],
    })
    assert "Klon ist abgelaufen" in response.text


def test_generate_missing_repo(client, tmp_path):
    response = client.post("/generate", data={"repo_path": str(tmp_path / "nope"), "playbook": ["x.yml"]})
    assert "Repository nicht gefunden" in response.text


def test_generate_invalid_yaml_shows_error(client, sample_repo):
    with open(os.path.join(sample_repo, "playbooks", "broken.yml"), "w") as f:
        f.write("- hosts: all\n  tasks: [\n")
    response = _generate(client, sample_repo, playbook=["playbooks/broken.yml"])
    assert "Ungültiges YAML" in response.text


def test_cache_dir_removed_on_shutdown():
    with TestClient(app) as c:
        cache_dir = c.app.state.repo_cache.base_dir
        assert os.path.isdir(cache_dir)
    assert not os.path.exists(cache_dir)


def _selected_tab(html):
    match = re.search(r'id="tab-(\w+)"[^>]*aria-selected="true"', html)
    return match.group(1) if match else None


def test_static_assets_served(client):
    for path in ("/static/style.css", "/static/app.js"):
        response = client.get(path)
        assert response.status_code == 200
    assert "/static/style.css" in client.get("/").text


def test_static_assets_revalidate(client):
    response = client.get("/static/app.js")
    assert response.headers["cache-control"] == "no-cache"
    assert "etag" in response.headers
    assert client.get("/").headers["cache-control"] == "no-cache"


def test_gzip(client):
    response = client.get("/static/style.css", headers={"Accept-Encoding": "gzip"})
    assert response.headers["content-encoding"] == "gzip"


def test_favicon(client):
    assert "/static/favicon.svg" in client.get("/").text
    response = client.get("/favicon.ico")
    assert response.status_code == 200
    assert response.headers["content-type"] == "image/svg+xml"


def test_tabs_follow_workflow(client, sample_repo):
    start = client.get("/").text
    assert _selected_tab(start) == "repo"
    assert re.search(r'id="tab-selection"[^>]*\sdisabled', start)
    assert re.search(r'id="panel-selection"[^>]*\shidden', start)

    scanned = client.post("/scan", data={"repo_input": sample_repo}).text
    assert _selected_tab(scanned) == "selection"
    assert re.search(r'id="tab-diagram"[^>]*\sdisabled', scanned)

    generated = _generate(client, sample_repo).text
    assert _selected_tab(generated) == "diagram"
    assert not re.search(r'id="panel-diagram"[^>]*\shidden', generated)
