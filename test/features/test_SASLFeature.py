"""SASL PLAIN authentication and in-band registration (XEP-0077), real database."""

import asyncio
import base64
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import AsyncMock, MagicMock, patch
from xml.etree import ElementTree as ET

import pytest
from sqlalchemy import select

from pyjabber import AppConfig
from pyjabber.db.database import DB
from pyjabber.db.model import Model
from pyjabber.features.SASL.SASL import SASL
from pyjabber.stream.JID import JID
from pyjabber.stream.utils.Enums import Stage
from pyjabber.utils.Exceptions import BadRequestException

PEER = ("127.0.0.1", 5000)
SASL_NS = "urn:ietf:params:xml:ns:xmpp-sasl"


def app_config(executor):
    return AppConfig.AppConfig(
        host="localhost",
        domains=["localhost"],
        ssl_context=MagicMock(),
        ssl_context_s2s=MagicMock(),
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
        semaphore=asyncio.Semaphore(2),
        process_pool_exe=executor,
        verbose=False,
        plugins=[],
        items={},
    )


@pytest.fixture
async def sasl(monkeypatch):
    with ThreadPoolExecutor(2) as executor:
        monkeypatch.setattr(AppConfig, "app_config", app_config(executor))
        await DB.setup_database()
        with patch(
            "pyjabber.features.SASL.SASL.ConnectionManager", return_value=AsyncMock()
        ):
            service = SASL(MagicMock(), MagicMock(), PEER)
            yield service
        await DB.close_engine_async()


def written(sasl):
    return [c.args[0] for c in sasl._transport.write.call_args_list]


def register_iq(username="user", password="secret", id_="r1"):
    fields = ""
    if username is not None:
        fields += f"<username>{username}</username>"
    if password is not None:
        fields += f"<password>{password}</password>"
    return ET.fromstring(
        f"<iq xmlns='jabber:client' type='set' id='{id_}'>"
        f"<query xmlns='jabber:iq:register'>{fields}</query></iq>"
    )


def auth(user, password):
    element = ET.Element(f"{{{SASL_NS}}}auth", attrib={"mechanism": "PLAIN"})
    element.text = base64.b64encode(f"\x00{user}\x00{password}".encode()).decode()
    return element


async def test_registration_stores_a_salted_hash(sasl):
    await sasl.feed(register_iq())

    response = ET.fromstring(written(sasl)[0])
    assert response.attrib["type"] == "result" and response.attrib["id"] == "r1"
    async with await DB.connection_async() as con:
        rows = (await con.execute(select(Model.Credentials))).all()
    assert [r.jid for r in rows] == ["user"]
    assert rows[0].hash_pwd.startswith("sha256$") and "secret" not in rows[0].hash_pwd


async def test_registering_an_existing_user_is_a_conflict(sasl):
    await sasl.feed(register_iq())
    await sasl.feed(register_iq(id_="r2"))
    assert b"conflict" in written(sasl)[1]


@pytest.mark.parametrize("username,password", [(None, "x"), ("user", None)])
async def test_registration_without_username_or_password(sasl, username, password):
    with pytest.raises(BadRequestException):
        await sasl.feed(register_iq(username, password))


async def test_registration_fields(sasl):
    await sasl.feed(
        ET.fromstring(
            "<iq xmlns='jabber:client' type='get' id='g1'>"
            "<query xmlns='jabber:iq:register'/></iq>"
        )
    )
    response = ET.fromstring(written(sasl)[0])
    assert response.attrib["id"] == "g1"
    query = response.find("{jabber:iq:register}query")
    assert [c.tag.split("}")[-1] for c in query] == ["username", "password"]


async def test_plain_auth_success(sasl):
    await sasl.feed(register_iq())
    result = await sasl.feed(auth("user", "secret"))

    assert result == Stage.AUTH
    assert written(sasl)[-1] == b"<success xmlns='urn:ietf:params:xml:ns:xmpp-sasl'/>"
    sasl._connection_manager.set_jid.assert_awaited_once_with(
        PEER, JID("user@localhost")
    )
    sasl._parser.reset_stack.assert_called_once()


@pytest.mark.parametrize("user,password", [("user", "wrong"), ("nobody", "secret")])
async def test_plain_auth_failure(sasl, user, password):
    await sasl.feed(register_iq())
    sasl._transport.write.reset_mock()

    assert await sasl.feed(auth(user, password)) is None

    # a single <failure/> (an unknown user used to get two)
    (failure,) = written(sasl)
    assert b"not-authorized" in failure
    sasl._connection_manager.close.assert_awaited_once_with(PEER)
    sasl._connection_manager.set_jid.assert_not_called()
