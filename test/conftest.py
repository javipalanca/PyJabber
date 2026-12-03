from unittest.mock import MagicMock

import pytest

from test.Model_test import ModelTest


@pytest.fixture
def model():
    mock = MagicMock()
    mock.Credentials = ModelTest.Credentials
    mock.Roster = ModelTest.Roster
    mock.Pubsub = ModelTest.Pubsub
    mock.PubsubSubscribers = ModelTest.PubsubSubscribers
    mock.PubsubItems = ModelTest.PubsubItems
    mock.PendingSubs = ModelTest.PendingSubs
    yield mock


@pytest.fixture(autouse=True)
def pyjabber_home(tmp_path_factory, monkeypatch):
    """The data directory of pyjabber (certificates) never is the user's one."""
    home = tmp_path_factory.mktemp("pyjabber-home")
    monkeypatch.setenv("PYJABBER_HOME", str(home))
    return home


@pytest.fixture(autouse=True)
def no_dns(monkeypatch):
    """No real SRV lookups: as if no domain published SRV records."""
    import dns.resolver

    from pyjabber.network import s2s_resolver

    async def lookup(domain):
        raise dns.resolver.NXDOMAIN()

    monkeypatch.setattr(s2s_resolver, "_lookup_srv", lookup)
