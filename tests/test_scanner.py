"""Tests für scanner.py (Dateisuche, Repo-Auflösung, Klon-Cache)."""

import os
import subprocess
import time

import pytest

from ansible_uml.config import load_ansible_cfg
from ansible_uml.scanner import (
    TEMP_PREFIX,
    RepoCache,
    find_inventories,
    find_playbooks,
    relative_paths,
    remove_stale_temp_dirs,
    resolve_repo,
    resolve_selection,
    validate_branch,
)


def _git(cwd, *args):
    subprocess.run(
        ["git", "-c", "user.name=t", "-c", "user.email=t@example.com", *args],
        cwd=cwd, check=True, capture_output=True,
    )


@pytest.fixture
def git_repo(tmp_path, sample_repo):
    """Lokales Git-Repo mit dem Beispiel-Repo auf Branch 'trunk' und 'feature'."""
    _git(sample_repo, "init", "-b", "trunk")
    _git(sample_repo, "add", ".")
    _git(sample_repo, "commit", "-m", "init")
    _git(sample_repo, "checkout", "-b", "feature")
    with open(os.path.join(sample_repo, "feature.yml"), "w") as f:
        f.write("- hosts: all\n  tasks: []\n")
    _git(sample_repo, "add", ".")
    _git(sample_repo, "commit", "-m", "feature")
    _git(sample_repo, "checkout", "trunk")
    return f"file://{sample_repo}"


@pytest.fixture
def cache(tmp_path):
    c = RepoCache(base_dir=str(tmp_path / "cache"))
    yield c
    c.cleanup()


class TestFindInventories:
    def test_sample_repo(self, sample_repo):
        found = relative_paths(find_inventories(sample_repo), sample_repo)
        assert found == ["hosts.yml", "inventory/production.yml", "inventory/staging.ini"]

    def test_executable_inventory_is_skipped(self, sample_repo):
        script = os.path.join(sample_repo, "inventory", "dynamic")
        with open(script, "w") as f:
            f.write("#!/usr/bin/env python3\nprint('{}')\n")
        os.chmod(script, 0o755)
        assert script not in find_inventories(sample_repo)

    def test_shebang_without_exec_bit_is_skipped(self, sample_repo):
        script = os.path.join(sample_repo, "inventory", "dynamic2")
        with open(script, "w") as f:
            f.write("#!/bin/sh\necho '{}'\n")
        assert script not in find_inventories(sample_repo)

    def test_ansible_cfg_inventory_outside_inventory_dir(self, sample_repo):
        os.makedirs(os.path.join(sample_repo, "envs"))
        with open(os.path.join(sample_repo, "envs", "prod"), "w") as f:
            f.write("[web]\nw1\n")
        with open(os.path.join(sample_repo, "ansible.cfg"), "w") as f:
            f.write("[defaults]\ninventory = envs/prod\n")
        assert os.path.join(sample_repo, "envs", "prod") in find_inventories(sample_repo)


class TestFindPlaybooks:
    def test_sample_repo(self, sample_repo):
        found = relative_paths(find_playbooks(sample_repo), sample_repo)
        # hosts.yml (Inventory) und tasks/*.yml (Task-Dateien) sind keine Playbooks
        assert found == ["playbooks/site.yml", "playbooks/sub/db.yml", "playbooks/web.yml"]


class TestAnsibleCfg:
    def test_paths_resolved(self, sample_repo):
        cfg = load_ansible_cfg(sample_repo)
        assert cfg.inventory == [os.path.join(sample_repo, "inventory", "production.yml")]
        assert cfg.roles_path == [os.path.join(sample_repo, "ansible_roles")]

    def test_missing_cfg(self, tmp_path):
        cfg = load_ansible_cfg(str(tmp_path))
        assert cfg.inventory == []
        assert cfg.roles_path == []


class TestValidateBranch:
    @pytest.mark.parametrize("branch", ["main", "feature/x", "v1.2.3", "release-1_0", ""])
    def test_valid(self, branch):
        assert validate_branch(branch) == branch

    @pytest.mark.parametrize("branch", ["-upload-pack=x", "a..b", "a b", "--x"])
    def test_invalid(self, branch):
        with pytest.raises(ValueError):
            validate_branch(branch)


class TestResolveRepo:
    def test_local_path(self, sample_repo, cache):
        assert resolve_repo(sample_repo, cache) == os.path.abspath(sample_repo)

    def test_file_is_rejected(self, sample_repo, cache):
        with pytest.raises(ValueError):
            resolve_repo(os.path.join(sample_repo, "hosts.yml"), cache)

    def test_clone_default_branch(self, git_repo, cache):
        path = resolve_repo(git_repo, cache)
        assert cache.owns(path)
        assert os.path.isfile(os.path.join(path, "playbooks", "site.yml"))
        assert not os.path.exists(os.path.join(path, "feature.yml"))

    def test_clone_branch(self, git_repo, cache):
        path = resolve_repo(git_repo, cache, "feature")
        assert os.path.isfile(os.path.join(path, "feature.yml"))

    def test_clone_is_shallow(self, git_repo, cache):
        path = resolve_repo(git_repo, cache)
        out = subprocess.run(["git", "rev-list", "--count", "HEAD"], cwd=path, capture_output=True, text=True)
        assert out.stdout.strip() == "1"

    def test_clone_is_cached(self, git_repo, cache):
        assert resolve_repo(git_repo, cache) == resolve_repo(git_repo, cache)

    def test_failed_clone_leaves_no_directory(self, tmp_path, cache):
        with pytest.raises(Exception):  # noqa: B017 - GitCommandError
            resolve_repo(f"file://{tmp_path}/does-not-exist", cache)
        assert os.listdir(cache.base_dir) == []


class TestRepoCache:
    def test_expired_clone_is_removed(self, git_repo, tmp_path):
        cache = RepoCache(ttl=0, base_dir=str(tmp_path / "c"))
        path = cache.get(git_repo)
        time.sleep(0.01)
        cache.purge_expired()
        assert not os.path.exists(path)
        cache.cleanup()

    def test_cleanup_removes_base_dir(self, tmp_path):
        cache = RepoCache(base_dir=str(tmp_path / "c"))
        cache.cleanup()
        assert not os.path.exists(cache.base_dir)

    def test_owns(self, tmp_path, cache):
        assert cache.owns(os.path.join(cache.base_dir, "x"))
        assert not cache.owns(str(tmp_path))


def test_remove_stale_temp_dirs(tmp_path, monkeypatch):
    monkeypatch.setattr("tempfile.gettempdir", lambda: str(tmp_path))
    old = tmp_path / f"{TEMP_PREFIX}old"
    new = tmp_path / f"{TEMP_PREFIX}new"
    old.mkdir()
    new.mkdir()
    os.utime(old, (0, 0))
    remove_stale_temp_dirs(max_age=60)
    assert not old.exists()
    assert new.exists()


def test_resolve_selection_roundtrip(sample_repo):
    paths = find_playbooks(sample_repo)
    assert resolve_selection(relative_paths(paths, sample_repo), sample_repo) == paths
