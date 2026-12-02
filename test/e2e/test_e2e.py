"""
Client-to-server end to end: a pyjabber server in a subprocess and slixmpp clients.
"""

import asyncio

import pytest

from test.e2e.clients import TIMEOUT, Client
from test.e2e.servers import PLUGINS

HOST = "localhost"


@pytest.fixture
def server(start_servers):
    (server,) = start_servers({HOST: {}}, federate=False)
    return server


async def test_connection(server):
    client = Client(f"test@{HOST}")
    await client.start(server.client_port)
    try:
        assert client.boundjid.bare == f"test@{HOST}"
        assert client.boundjid.resource
    finally:
        await client.stop()


async def test_unauthorized(start_servers):
    # Without in-band registration, an unknown account cannot log in
    plugins = [p for p in PLUGINS if p != "jabber:iq:register"]
    (server,) = start_servers({HOST: {"plugins": plugins}}, federate=False)

    client = Client(f"test@{HOST}", password="4321")
    failed = asyncio.get_running_loop().create_future()
    client.add_event_handler("failed_auth", lambda _: failed.set_result(True))
    client.connect(host="127.0.0.1", port=server.client_port)
    try:
        await asyncio.wait_for(failed, TIMEOUT)
        assert not client.session.done()
    finally:
        await client.stop()


async def test_roster(server):
    client = Client(f"roster@{HOST}")
    await client.start(server.client_port)
    try:
        await client.update_roster(f"friend@{HOST}", name="Friend")
        roster = await client.get_roster()
        items = roster["roster"]["items"]
        assert items[f"friend@{HOST}"]["name"] == "Friend"
        assert items[f"friend@{HOST}"]["subscription"] == "none"
    finally:
        await client.stop()


async def test_init_presence(server):
    alice = Client(f"alice@{HOST}")
    carol = Client(f"carol@{HOST}")
    await alice.start(server.client_port)
    await carol.start(server.client_port)
    try:
        carol.send_presence(pto=f"alice@{HOST}", ptype="subscribe")
        await alice.next_presence(type="subscribe", from_=f"carol@{HOST}")
        alice.send_presence(pto=f"carol@{HOST}", ptype="subscribed")
        # The approval comes with the presence of alice's available resource
        await carol.next_presence(type="subscribed")
        await carol.next_presence(type="available", from_=str(alice.boundjid))

        # A new resource of carol receives alice's presence on its initial presence
        tablet = Client(f"carol@{HOST}")
        await tablet.start(server.client_port)
        try:
            await tablet.next_presence(type="available", from_=str(alice.boundjid))
        finally:
            await tablet.stop()
    finally:
        await alice.stop()
        await carol.stop()
