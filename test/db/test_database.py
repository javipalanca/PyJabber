import os
from unittest.mock import MagicMock, call, patch

import pytest
from sqlalchemy import insert, inspect, select

from pyjabber.db.database import DB
from pyjabber.db.model import Model

MODULE = "pyjabber.db.database"


@pytest.fixture
def config():
    with (
        patch(f"{MODULE}.AppConfig") as mock_config,
        patch.object(DB, "_engine", None),
    ):
        mock_config.app_config.database_debug = False
        mock_config.app_config.database_in_memory = False
        mock_config.app_config.database_purge = False
        yield mock_config.app_config


async def tables():
    async with await DB.connection_async() as con:
        return await con.run_sync(lambda c: set(inspect(c).get_table_names()))


async def credentials():
    async with await DB.connection_async() as con:
        return (await con.execute(select(Model.Credentials.c.jid))).scalars().all()


async def test_setup_database_in_memory(config):
    config.database_in_memory = True
    with patch(f"{MODULE}.logger") as mock_log:
        await DB.setup_database()

    mock_log.info.assert_called_with(
        "Using db on memory. ANY CHANGE WILL BE LOST AFTER SERVER SHUTDOWN!"
    )
    assert "credentials" in await tables()
    await DB.close_engine_async()


async def test_setup_database_new_file(config, tmp_path):
    config.database_path = str(tmp_path / "new.db")
    with patch(f"{MODULE}.logger") as mock_log:
        await DB.setup_database()

    mock_log.info.assert_called_with("No db found. Initializing one...")
    assert os.path.isfile(config.database_path)
    assert {"credentials", "roster", "pending_subs"} <= await tables()
    await DB.close_engine_async()


async def test_setup_database_existing_file_keeps_the_data(config, tmp_path):
    config.database_path = str(tmp_path / "data.db")
    await DB.setup_database()
    async with await DB.connection_async() as con:
        await con.execute(insert(Model.Credentials).values(jid="u", hash_pwd="x"))
        await con.commit()
    await DB.close_engine_async()

    with patch(f"{MODULE}.DB._init_metadata") as mock_init:
        await DB.setup_database()
    mock_init.assert_not_called()  # the migrations take care of an existing db
    assert await credentials() == ["u"]
    await DB.close_engine_async()


async def test_setup_database_purge(config, tmp_path):
    config.database_path = str(tmp_path / "data.db")
    await DB.setup_database()
    async with await DB.connection_async() as con:
        await con.execute(insert(Model.Credentials).values(jid="u", hash_pwd="x"))
        await con.commit()
    await DB.close_engine_async()

    config.database_purge = True
    await DB.setup_database()
    assert await credentials() == []
    assert "credentials" in await tables()  # recreated empty
    await DB.close_engine_async()


def test_migration(config):
    config.root_path = "root"
    config.database_path = "absolute_path"
    with (
        patch(f"{MODULE}.Config") as mock_alembic_config,
        patch(f"{MODULE}.command") as mock_command,
    ):
        DB.run_db_migrations()

    mock_alembic_config.return_value.set_main_option.assert_has_calls(
        [
            call("script_location", os.path.join("root", "..", "alembic_local")),
            call("sqlalchemy.url", "sqlite:///absolute_path"),
        ]
    )
    mock_command.upgrade.assert_called_with(mock_alembic_config.return_value, "head")


def test_connection_uses_the_engine():
    engine = MagicMock()
    with patch.object(DB, "_engine", engine):
        assert DB.connection() is engine.connect.return_value
