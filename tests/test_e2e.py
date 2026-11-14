"""Ende-zu-Ende-Tests: Beispiel-Repo -> Scanner -> Parser -> Mermaid (-> mmdc)."""

import os
import shutil
import subprocess
import sys

import pytest

from ansible_uml.cli import main
from ansible_uml.mermaid import generate_diagram
from ansible_uml.parser import parse_all
from ansible_uml.scanner import find_inventories, find_playbooks


@pytest.fixture
def diagram(sample_repo):
    data = parse_all(find_inventories(sample_repo), find_playbooks(sample_repo), sample_repo)
    return generate_diagram(data, "LR", sample_repo)


class TestSampleRepoDiagram:
    def test_inventory_hierarchy(self, diagram):
        assert "grp_prod --> grp_web" in diagram
        assert "grp_web --- host_web1" in diagram
        assert "host_web02_example_com" in diagram
        assert "grp_ungrouped --- host_lonely-host" in diagram

    def test_plugin_and_readme_ignored(self, diagram):
        assert "regions" not in diagram
        assert "README" not in diagram

    def test_host_patterns(self, diagram):
        assert 'grp_web -->|"runs"| pb_playbooks_web_yml' in diagram
        assert 'grp_prod -->|"runs (intersect)"| pb_playbooks_web_yml' in diagram
        assert 'grp_end -.->|"excluded"| pb_playbooks_web_yml' in diagram
        assert "pattern__extra_hosts_" in diagram

    def test_imports(self, diagram):
        assert 'pb_playbooks_site_yml -->|"imports"| pb_playbooks_web_yml' in diagram
        assert 'pb_playbooks_site_yml -->|"imports"| pb_playbooks_sub_db_yml' in diagram

    def test_roles(self, diagram):
        # roles_path aus ansible.cfg und klassisches roles/-Verzeichnis
        assert "Nginx extra" in diagram
        assert "Legacy role task" in diagram
        assert 'role_nginx -->|"depends"| role_common' in diagram
        assert "tasks_from: setup" in diagram
        assert "Nginx setup entry point" in diagram
        assert "community.general.foo (extern)" in diagram

    def test_handlers(self, diagram):
        # notify auf listen-Topic landet beim lauschenden Handler
        assert '-.->|"notifies"| handler_restart_app' in diagram
        assert "handler_web_changed" not in diagram
        assert '-.->|"notifies"| handler_reload_nginx' in diagram

    def test_unnamed_task_uses_module(self, diagram):
        assert '["ansible.builtin.debug"]' in diagram

    def test_label_escaping(self, diagram):
        assert "Deploy #quot;app#quot; #lt;v2#gt; #35;1" in diagram

    def test_uses_edge_not_duplicated(self, diagram):
        assert diagram.count('==>|"uses"| role_nginx') == 1


def test_output_is_deterministic(sample_repo):
    """Gleiche Eingabe -> gleiche Ausgabe, auch bei anderem Hash-Seed."""
    outputs = []
    for seed in ("1", "2"):
        env = {**os.environ, "PYTHONHASHSEED": seed}
        result = subprocess.run(
            [sys.executable, "-m", "ansible_uml", sample_repo],
            env=env, capture_output=True, text=True, check=True,
        )
        outputs.append(result.stdout)
    assert outputs[0] == outputs[1]


class TestCli:
    def test_writes_file(self, sample_repo, tmp_path):
        out = tmp_path / "d.mmd"
        assert main([sample_repo, "-o", str(out), "-l", "TD"]) == 0
        assert out.read_text().startswith("graph TD")

    def test_selection_and_filters(self, sample_repo, capsys):
        assert main([sample_repo, "-p", "playbooks/web.yml", "--no-hosts", "--no-tasks"]) == 0
        out = capsys.readouterr().out
        assert "fa:fa-server" not in out
        assert "Common task" not in out
        assert "playbooks/sub/db.yml" not in out

    def test_empty_repo_fails(self, tmp_path, capsys):
        assert main([str(tmp_path)]) == 1
        assert "Keine Inventories" in capsys.readouterr().err


MMDC = os.environ.get("MMDC") or shutil.which("mmdc")


@pytest.mark.skipif(not MMDC, reason="mermaid-cli (mmdc) nicht installiert; Pfad über MMDC setzbar")
def test_mermaid_cli_accepts_diagram(diagram, tmp_path):
    """Das erzeugte Diagramm muss sich mit Mermaid rendern lassen."""
    source = tmp_path / "diagram.mmd"
    source.write_text(diagram)
    puppeteer_cfg = tmp_path / "puppeteer.json"
    puppeteer_cfg.write_text('{"args": ["--no-sandbox"]}')
    result = subprocess.run(
        [str(MMDC), "-p", str(puppeteer_cfg), "-i", str(source), "-o", str(tmp_path / "out.svg")],
        capture_output=True, text=True, timeout=180,
    )
    assert result.returncode == 0, result.stderr
    assert (tmp_path / "out.svg").stat().st_size > 0
