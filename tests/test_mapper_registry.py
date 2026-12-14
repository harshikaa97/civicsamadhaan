"""Regression test for a bug the rest of the suite cannot see.

Every other test imports the models it needs, so the SQLAlchemy registry is
always complete by the time a query runs. A real process is not like that: it
imports ``app.main`` and nothing else. If a relationship names a class that was
never imported, mapper configuration fails on the first query and the API returns
500 for a valid request.

That is why this runs in a subprocess. It is the only way to get an import graph
that looks like production.
"""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]


def test_create_app_leaves_every_mapper_configured(migrated_database: str) -> None:
    """Building the app alone must be enough to resolve all relationships.

    ``configure_mappers()`` is the exact step that failed in production; forcing
    it here turns a first-request 500 into a test failure.
    """
    program = (
        "import app.main\n"
        "from sqlalchemy.orm import configure_mappers\n"
        "configure_mappers()\n"
        "print('mappers configured')\n"
    )

    result = subprocess.run(
        [sys.executable, "-c", program],
        cwd=PROJECT_ROOT,
        env={**os.environ, "DATABASE_URL": migrated_database},
        capture_output=True,
        text=True,
    )

    assert result.returncode == 0, result.stderr
    assert "mappers configured" in result.stdout


def test_create_user_script_leaves_every_mapper_configured(migrated_database: str) -> None:
    """The CLI is a second entry point, with the same failure mode.

    This one was found by running the command, not by the suite: the script
    imported the users module only, so the first query failed on
    ``Grievance.reporter_id``. Importing just the script must be enough.
    """
    program = (
        "import app.scripts.create_user\n"
        "from sqlalchemy.orm import configure_mappers\n"
        "configure_mappers()\n"
        "print('mappers configured')\n"
    )

    result = subprocess.run(
        [sys.executable, "-c", program],
        cwd=PROJECT_ROOT,
        env={**os.environ, "DATABASE_URL": migrated_database},
        capture_output=True,
        text=True,
    )

    assert result.returncode == 0, result.stderr
    assert "mappers configured" in result.stdout
