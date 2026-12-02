import logging
import os

import sqlalchemy
from alembic import command
from alembic.config import Config
from loguru import logger
from sqlalchemy import MetaData, StaticPool, event
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine, create_async_engine

from pyjabber import AppConfig
from pyjabber.db.model import Model


class DB:
    _engine = None

    @staticmethod
    def connection() -> sqlalchemy.Connection:  # pragma: no cover
        """
        Returns an already crafted connection with the db.
        It takes the parameters from the server configuration
        (i.e., DB path | DB in memory)
        """
        return DB._engine.connect()

    @staticmethod
    async def connection_async() -> AsyncConnection:  # pragma: no cover
        """
        Returns an already crafted connection with the db.
        It takes the parameters from the server configuration
        (i.e., DB path | DB in memory)
        """
        return DB._engine.connect()

    @staticmethod
    def close_engine():
        """
        Safely dispose the global engine instance used across the protocols
        """
        DB._engine.dispose()

    @staticmethod
    async def close_engine_async():
        """
        Safely dispose the global engine instance used across the protocols
        """
        await DB._engine.dispose()

    @staticmethod
    async def setup_database() -> AsyncEngine:
        """
        Initialize the db that will be used in the protocols session.
        It can be adjusted by the parameters passed in the Server constructor,
        as it will be
        read via the metadata class
        :return: SQLAlchemy Engine
        """
        if not AppConfig.app_config.database_debug:
            for log_name in [
                "sqlalchemy.engine",
                "sqlalchemy.pool",
                "sqlite3",
                "aiosqlite",
            ]:
                logging.getLogger(log_name).setLevel(logging.WARNING)

        if AppConfig.app_config.database_in_memory:
            logger.info(
                "Using db on memory. ANY CHANGE WILL BE LOST AFTER SERVER SHUTDOWN!"
            )
            DB._engine = create_async_engine(
                url="sqlite+aiosqlite:///:memory:",
                isolation_level="AUTOCOMMIT",
                poolclass=StaticPool,
                connect_args={"check_same_thread": False},
                echo=AppConfig.app_config.database_debug,
            )

            @event.listens_for(DB._engine.sync_engine, "connect")
            def set_sqlite_pragma(dbapi_connection, _):
                cursor = dbapi_connection.cursor()
                cursor.execute("PRAGMA synchronous=OFF")
                cursor.execute("PRAGMA journal_mode=MEMORY")
                cursor.close()

        elif os.path.isfile(AppConfig.app_config.database_path):
            DB._engine = create_async_engine(
                url=f"sqlite+aiosqlite:///{AppConfig.app_config.database_path}",
                echo=AppConfig.app_config.database_debug,
            )
            if not AppConfig.app_config.database_purge:
                return DB._engine

            logger.warning("Purging the database: all the stored data is deleted")
            await DB._purge(DB._engine)

        else:
            logger.info("No db found. Initializing one...")
            DB._engine = create_async_engine(
                f"sqlite+aiosqlite:///{AppConfig.app_config.database_path}",
                echo=AppConfig.app_config.database_debug,
            )

            @event.listens_for(DB._engine.sync_engine, "connect")
            def set_sqlite_pragma(dbapi_connection, _):
                cursor = dbapi_connection.cursor()
                cursor.execute("PRAGMA journal_mode=WAL")
                cursor.execute("PRAGMA synchronous=NORMAL")
                cursor.execute("PRAGMA cache_size=-20000")
                cursor.close()

        await DB._init_metadata(DB._engine)
        return DB._engine

    @staticmethod
    async def _purge(engine: AsyncEngine):
        """Drops every table of the database (``--database_purge``)."""

        def sync_drop_all(connection):
            metadata = MetaData()
            metadata.reflect(bind=connection)
            metadata.drop_all(bind=connection)

        async with engine.begin() as conn:
            await conn.run_sync(sync_drop_all)

    @staticmethod
    async def _init_metadata(engine: AsyncEngine):
        def sync_create_all(connection):
            Model.server_metadata.create_all(connection)

        async with engine.begin() as conn:
            await conn.run_sync(sync_create_all)

    @staticmethod
    def run_db_migrations() -> None:
        cfg = Config()
        cfg.set_main_option(
            "script_location",
            os.path.join(AppConfig.app_config.root_path, "..", "alembic_local"),
        )
        cfg.set_main_option(
            "sqlalchemy.url", f"sqlite:///{AppConfig.app_config.database_path}"
        )
        command.upgrade(cfg, "head")
