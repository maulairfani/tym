"""Versioning consistency tests: SemVer, CLI, API, MCP, and DB schema version."""

from __future__ import annotations

import importlib.metadata
import re
import sys

import pytest
from fastapi.testclient import TestClient

from tym import __version__
from tym import mcp_server as mcp_server_module
from tym.db import SCHEMA_VERSION, Database
from tym.main import create_app
from tym.main import main as tym_main
from tym.service import TymService


def test_version_is_semver_and_matches_package_metadata():
    assert re.fullmatch(r"\d+\.\d+\.\d+", __version__)
    assert importlib.metadata.version("tym") == __version__


def test_mcp_server_reports_tym_version():
    assert mcp_server_module.mcp._mcp_server.version == __version__  # noqa: SLF001


def test_cli_version_flags(monkeypatch, capsys):
    monkeypatch.setattr(sys, "argv", ["tym", "--version"])
    tym_main()
    assert capsys.readouterr().out == f"tym {__version__}\n"

    monkeypatch.setattr(sys, "argv", ["tym-mcp", "--version"])
    mcp_server_module.main()
    assert capsys.readouterr().out == f"tym-mcp {__version__}\n"


def test_api_exposes_version_and_schema_version(service: TymService):
    app = create_app(
        service.settings,
        service=service,
        enable_mcp_http=False,
        enable_scheduler=False,
        enable_telegram=False,
    )
    with TestClient(app) as client:
        health = client.get("/health").json()
        assert health["version"] == __version__
        assert health["schema_version"] == SCHEMA_VERSION
        root = client.get("/").json()
        assert root["version"] == __version__
        openapi = client.get("/openapi.json").json()
        assert openapi["info"]["version"] == __version__


def test_database_schema_version_bootstrap_idempotency_and_guard(tmp_path):
    db = Database(tmp_path / "versioned.db")
    assert db.schema_version() == 0  # uninitialised SQLite default
    db.init_schema()
    assert SCHEMA_VERSION == 2
    assert db.schema_version() == SCHEMA_VERSION
    db.init_schema()  # idempotent reopen
    assert db.schema_version() == SCHEMA_VERSION

    # Simulate a DB written by a newer Tym build -> refuse to touch it
    with db.connection() as conn:
        conn.execute(f"PRAGMA user_version = {SCHEMA_VERSION + 1};")
    assert db.schema_version() == SCHEMA_VERSION + 1
    with pytest.raises(RuntimeError, match="newer than this Tym"):
        db.init_schema()


def test_unversioned_existing_db_is_upgraded_to_current_schema(tmp_path):
    """A DB created before PRAGMA user_version existed should be stamped on init."""
    path = tmp_path / "legacy.db"
    db = Database(path)
    db.init_schema()
    with db.connection() as conn:
        conn.execute("PRAGMA user_version = 0;")
    assert db.schema_version() == 0
    # Add a block to ensure init_schema keeps existing data
    with db.connection() as conn:
        conn.execute(
            "INSERT INTO time_blocks (block_date, title, start_time, end_time, planned_minutes)"
            " VALUES ('2026-12-16', 'Existing', '09:00', '10:00', 60)"
        )
    db.init_schema()
    assert db.schema_version() == SCHEMA_VERSION
    assert len(db.blocks_for_date("2026-12-16")) == 1


def test_v1_database_migrates_to_v2_and_adds_chat_messages(tmp_path):
    db = Database(tmp_path / "v1.db")
    db.init_schema()
    # Simulate a v1 schema (no chat_messages table, user_version=1)
    with db.connection() as conn:
        conn.execute("DROP TABLE chat_messages")
        conn.execute("PRAGMA user_version = 1")
        conn.execute(
            "INSERT INTO time_blocks (block_date, title, start_time, end_time, planned_minutes)"
            " VALUES ('2026-12-16', 'Legacy block', '09:00', '10:00', 60)"
        )
    assert db.schema_version() == 1
    db.init_schema()
    assert db.schema_version() == 2
    assert len(db.blocks_for_date("2026-12-16")) == 1
    saved = db.add_chat_message("12345", "user", "halo")
    assert saved["content"] == "halo"
    assert [m["content"] for m in db.get_chat_messages("12345")] == ["halo"]


def test_config_does_not_hardcode_a_second_version():
    # pyproject uses dynamic version from tym.__version__
    from pathlib import Path

    pyproject = Path(__file__).resolve().parents[1] / "pyproject.toml"
    text = pyproject.read_text()
    assert 'dynamic = ["version"]' in text
    assert '[tool.hatch.version]' in text
    assert 'path = "src/tym/__init__.py"' in text
