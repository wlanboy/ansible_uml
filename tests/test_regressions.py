"""Regressionstests für die P1-Bugs aus todo.md."""

import os

import yaml

from ansible_uml.mermaid import DiagramBuilder, generate_diagram
from ansible_uml.parser import (
    AnsibleData,
    ParseContext,
    expand_host_range,
    extract_task_info,
    is_playbook_content,
    parse_all,
    parse_host_patterns,
    parse_inventory,
    parse_playbook,
)


def _write(path, content):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        f.write(content if isinstance(content, str) else yaml.dump(content, sort_keys=False))
    return str(path)


# ============================================================
# Inventory
# ============================================================

class TestChildGroupKeepsHosts:
    def test_referenced_child_keeps_hosts(self, tmp_path):
        path = _write(tmp_path / "inv.yml", {
            "all": {"children": {
                "web": {"hosts": {"a1": None}},
                "prod": {"children": {"web": None}},
            }},
        })
        inv = parse_inventory(path)
        assert inv.groups["web"] == ["a1"]
        assert inv.children["prod"] == ["web"]
        assert inv.children["all"] == ["web", "prod"]

    def test_groups_merged_across_inventories(self, tmp_path):
        a = _write(tmp_path / "a.yml", {"web": {"hosts": {"w1": None}}})
        b = _write(tmp_path / "b.ini", "[web]\nw2\n")
        data = parse_all([a, b], [], str(tmp_path))
        assert data.groups["web"] == ["w1", "w2"]


class TestIniInventory:
    def test_hosts_before_section_are_ungrouped(self, tmp_path):
        inv = parse_inventory(_write(tmp_path / "hosts", "lonely\n[web]\nw1\n"))
        assert inv.groups["ungrouped"] == ["lonely"]

    def test_children_recorded(self, tmp_path):
        inv = parse_inventory(_write(tmp_path / "hosts", "[web]\nw1\n[prod:children]\nweb\n"))
        assert inv.children == {"prod": ["web"]}

    def test_ranges_expanded(self, tmp_path):
        inv = parse_inventory(_write(tmp_path / "hosts", "[web]\nweb[01:03].example.com\n"))
        assert inv.groups["web"] == ["web01.example.com", "web02.example.com", "web03.example.com"]


class TestExpandHostRange:
    def test_numeric_without_padding(self):
        assert expand_host_range("h[1:3]") == ["h1", "h2", "h3"]

    def test_stride(self):
        assert expand_host_range("h[0:6:3]") == ["h0", "h3", "h6"]

    def test_alpha(self):
        assert expand_host_range("db-[a:c]") == ["db-a", "db-b", "db-c"]

    def test_multiple_ranges(self):
        assert expand_host_range("r[1:2]n[1:2]") == ["r1n1", "r1n2", "r2n1", "r2n2"]

    def test_too_large_range_stays_unexpanded(self):
        assert expand_host_range("h[1:99999]") == ["h[1:99999]"]


class TestInventoryPlugin:
    def test_plugin_is_skipped(self, tmp_path):
        inv = parse_inventory(_write(tmp_path / "aws_ec2.yml", {"plugin": "aws_ec2", "regions": ["x"]}))
        assert inv.is_plugin
        assert inv.groups == {}


class TestFileErrors:
    def test_unreadable_inventory_raises_value_error(self, tmp_path):
        path = tmp_path / "bin.ini"
        path.write_bytes(b"\xff\xfe\x00")
        try:
            parse_inventory(str(path))
        except ValueError as e:
            assert "bin.ini" in str(e)
        else:
            raise AssertionError("ValueError erwartet")

    def test_missing_playbook_raises_value_error(self, tmp_path):
        try:
            parse_playbook(str(tmp_path / "missing.yml"), str(tmp_path))
        except ValueError as e:
            assert "missing.yml" in str(e)
        else:
            raise AssertionError("ValueError erwartet")


# ============================================================
# Tasks / Includes
# ============================================================

class TestIncludes:
    def test_recursive_include_does_not_loop(self, tmp_path):
        _write(tmp_path / "a.yml", [{"include_tasks": "b.yml"}])
        _write(tmp_path / "b.yml", [{"include_tasks": "a.yml"}])
        pb = _write(tmp_path / "pb.yml", [{"hosts": "all", "tasks": [{"include_tasks": "a.yml"}]}])
        result = parse_playbook(pb, str(tmp_path))
        a = result["plays"][0]["tasks"][0]
        b = a["included_tasks"][0]
        assert b["included_tasks"][0].get("recursive") is True

    def test_nested_include_relative_to_including_file(self, tmp_path):
        _write(tmp_path / "tasks" / "outer.yml", [{"include_tasks": "inner.yml"}])
        _write(tmp_path / "tasks" / "inner.yml", [{"name": "Inner", "ping": None}])
        pb = _write(tmp_path / "pb.yml", [{"hosts": "all", "tasks": [{"include_tasks": "tasks/outer.yml"}]}])
        outer = parse_playbook(pb, str(tmp_path))["plays"][0]["tasks"][0]
        inner = outer["included_tasks"][0]
        assert inner["included_tasks"][0]["name"] == "Inner"

    def test_jinja_include_is_not_resolved(self):
        info = extract_task_info({"include_tasks": "{{ os }}.yml"}, ParseContext("/tmp", "/tmp/pb.yml"))
        assert info["type"] == "include"
        assert info["include_path"] == ""


class TestFqcn:
    ctx = ParseContext("/nonexistent", "/nonexistent/pb.yml")

    def test_builtin_include_tasks(self):
        info = extract_task_info({"ansible.builtin.include_tasks": "x.yml"}, self.ctx)
        assert info["type"] == "include"
        assert info["include_file"] == "x.yml"

    def test_builtin_import_tasks_dict(self):
        info = extract_task_info({"ansible.builtin.import_tasks": {"file": "y.yml"}}, self.ctx)
        assert info["include_file"] == "y.yml"

    def test_legacy_include(self):
        info = extract_task_info({"include": "z.yml foo=bar"}, self.ctx)
        assert info["include_file"] == "z.yml"

    def test_builtin_include_role_with_tasks_from(self):
        info = extract_task_info(
            {"ansible.builtin.include_role": {"name": "web", "tasks_from": "setup"}}, self.ctx
        )
        assert info["type"] == "role"
        assert info["role_name"] == "web"
        assert info["tasks_from"] == "setup"

    def test_builtin_import_playbook(self, tmp_path):
        pb = _write(tmp_path / "site.yml", [{"ansible.builtin.import_playbook": "web.yml"}])
        result = parse_playbook(pb, str(tmp_path))
        assert result["imported_playbooks"] == [str(tmp_path / "web.yml")]


class TestUnnamedTask:
    def test_module_name_as_label(self):
        info = extract_task_info({"ansible.builtin.copy": {"src": "a"}, "when": "x"}, ParseContext("/", "/pb.yml"))
        assert info["name"] == "ansible.builtin.copy"

    def test_action_keyword(self):
        info = extract_task_info({"action": "shell echo hi"}, ParseContext("/", "/pb.yml"))
        assert info["name"] == "shell"


# ============================================================
# Host-Patterns
# ============================================================

class TestHostPatterns:
    def test_colon_separated(self):
        assert parse_host_patterns("web:db") == [{"op": "", "term": "web"}, {"op": "", "term": "db"}]

    def test_comma_separated(self):
        assert [p["term"] for p in parse_host_patterns("web,db")] == ["web", "db"]

    def test_operators(self):
        assert parse_host_patterns("web:&prod:!staging") == [
            {"op": "", "term": "web"},
            {"op": "&", "term": "prod"},
            {"op": "!", "term": "staging"},
        ]

    def test_list(self):
        assert [p["term"] for p in parse_host_patterns(["web", "db"])] == ["web", "db"]

    def test_jinja_stays_single_term(self):
        assert parse_host_patterns("{{ target }}") == [{"op": "", "term": "{{ target }}"}]

    def test_slice_not_split(self):
        assert parse_host_patterns("web[0:2]") == [{"op": "", "term": "web[0:2]"}]

    def test_none(self):
        assert parse_host_patterns(None) == []


class TestPlaybookDetection:
    def test_inventory_is_not_a_playbook(self):
        assert not is_playbook_content({"all": {"hosts": {"localhost": None}}})

    def test_task_list_is_not_a_playbook(self):
        assert not is_playbook_content([{"name": "x", "ping": None}])

    def test_playbook(self):
        assert is_playbook_content([{"hosts": "all"}, {"import_playbook": "x.yml"}])


# ============================================================
# Mermaid-IDs und Labels
# ============================================================

class TestNodeIds:
    def test_colliding_names_get_distinct_ids(self):
        builder = DiagramBuilder()
        assert builder.node_id("grp", "web.prod") != builder.node_id("grp", "web_prod")

    def test_same_key_same_id(self):
        builder = DiagramBuilder()
        assert builder.node_id("grp", "web") == builder.node_id("grp", "web")

    def test_group_and_host_with_same_name(self):
        data = AnsibleData(groups={"db": ["db"]})
        diagram = generate_diagram(data)
        assert "grp_db --- host_db" in diagram

    def test_reserved_word_is_prefixed(self):
        diagram = generate_diagram(AnsibleData(groups={"end": ["graph"]}))
        assert "grp_end[[" in diagram
        assert "host_graph((" in diagram
        assert "\n        end[" not in diagram

    def test_same_basename_playbooks_are_distinct(self):
        data = AnsibleData()
        for path in ("/r/a/site.yml", "/r/b/site.yml"):
            data.playbooks[path] = {"name": "site.yml", "path": path, "plays": [], "imported_playbooks": []}
        diagram = generate_diagram(data, repo_path="/r")
        assert "pb_a_site_yml" in diagram
        assert "pb_b_site_yml" in diagram
        assert "a/site.yml" in diagram

    def test_group_label_is_escaped(self):
        diagram = generate_diagram(AnsibleData(groups={'we"b': []}))
        assert "we#quot;b" in diagram
        assert 'we"b' not in diagram
