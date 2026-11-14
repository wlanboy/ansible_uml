"""Gemeinsame Fixtures."""

import os
import shutil

import pytest

SAMPLE_REPO = os.path.join(os.path.dirname(__file__), "fixtures", "sample_repo")


@pytest.fixture
def sample_repo(tmp_path):
    """Kopie des Beispiel-Repos (Tests dürfen sie verändern)."""
    target = tmp_path / "sample_repo"
    shutil.copytree(SAMPLE_REPO, target)
    return str(target)
