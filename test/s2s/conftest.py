from unittest.mock import MagicMock

import pytest

from pyjabber import AppConfig

HOST = "a.test"
REMOTE = "b.test"


def app_config(**overrides):
    values = dict(
        host=HOST,
        domains=["127.0.0.1", HOST],
        ssl_context=MagicMock(),
        ssl_context_s2s=MagicMock(),
        ssl_context_s2s_incoming=MagicMock(),
        connection_timeout=60,
        server_port=5269,
        family=MagicMock(),
        config_path="",
        cert_path="",
        root_path="",
        database_path="",
        database_in_memory=True,
        database_purge=False,
        database_debug=False,
        message_persistence=False,
        semaphore=MagicMock(),
        process_pool_exe=MagicMock(),
        verbose=False,
        plugins=[],
        items={"pubsub.$": {}},
    )
    values.update(overrides)
    return AppConfig.AppConfig(**values)


@pytest.fixture
def config(monkeypatch):
    config = app_config()
    monkeypatch.setattr(AppConfig, "app_config", config)
    return config


def open_transport(peer=("127.0.0.1", 5269)):
    transport = MagicMock()
    transport.is_closing.return_value = False
    transport.get_extra_info.return_value = peer
    return transport


def written(transport):
    return [call.args[0] for call in transport.write.call_args_list]
