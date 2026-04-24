import sqlite3
from unittest.mock import patch


def test_ensure_database_schema_applies_latest_migration(tmp_path):
    from claw.db import ensure_database_schema

    db_path = tmp_path / "claw.db"
    ensure_database_schema(f"sqlite+aiosqlite:///{db_path}")

    conn = sqlite3.connect(db_path)
    try:
        columns = {row[1] for row in conn.execute("PRAGMA table_info(user_profile)")}
        revision = conn.execute("SELECT version_num FROM alembic_version").fetchone()
    finally:
        conn.close()

    assert "scraper_config" in columns
    assert revision == ("002",)


def test_main_runs_schema_upgrade_before_starting_event_loop():
    import claw.main as main_mod

    events: list[str] = []

    def _run_stub(coro):
        events.append("run")
        coro.close()

    with (
        patch.object(main_mod, "configure_logging", side_effect=lambda: events.append("logging")),
        patch.object(
            main_mod,
            "ensure_database_schema",
            side_effect=lambda: events.append("schema"),
        ),
        patch.object(main_mod.asyncio, "run", side_effect=_run_stub),
    ):
        main_mod.main()

    assert events == ["logging", "schema", "run"]
