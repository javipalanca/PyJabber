import asyncio
import ssl

from slixmpp import ClientXMPP
from slixmpp.exceptions import IqError
from slixmpp.xmlstream.handler import Callback
from slixmpp.xmlstream.matcher import MatchXPath

TIMEOUT = 15


class Client(ClientXMPP):
    """
    Test client: registers its account (XEP-0077) and keeps every message and
    presence received, to be awaited with ``next_message`` / ``next_presence``.
    """

    def __init__(self, jid: str, password: str = "1234", initial_presence=True):
        super().__init__(jid, password)
        self.ssl_context.check_hostname = False
        self.ssl_context.verify_mode = ssl.CERT_NONE
        self.register_plugin("xep_0077")
        self.register_plugin("xep_0199")

        # Subscriptions are answered by the tests
        self.roster.auto_authorize = None
        self.roster.auto_subscribe = False

        self._initial_presence = initial_presence
        self.session = asyncio.get_event_loop().create_future()
        self.messages: asyncio.Queue = asyncio.Queue()
        self.presences: asyncio.Queue = asyncio.Queue()

        self.add_event_handler("register", self._register)
        self.add_event_handler("session_start", self._session_start)
        self.register_handler(
            Callback(
                "all messages",
                MatchXPath("{jabber:client}message"),
                self.messages.put_nowait,
            )
        )
        self.register_handler(
            Callback(
                "all presences",
                MatchXPath("{jabber:client}presence"),
                self.presences.put_nowait,
            )
        )

    async def _register(self, _):
        iq = self.Iq()
        iq["type"] = "set"
        iq["register"]["username"] = self.boundjid.user
        iq["register"]["password"] = self.password
        try:
            await iq.send()
        except IqError:
            pass  # already registered

    async def _session_start(self, _):
        await self.get_roster()
        if self._initial_presence:
            self.send_presence()
        if not self.session.done():
            self.session.set_result(True)

    async def start(self, port: int):
        self.connect(host="127.0.0.1", port=port)
        await asyncio.wait_for(self.session, TIMEOUT)

    async def stop(self):
        self.disconnect()
        try:
            await asyncio.wait_for(self.disconnected, TIMEOUT)
        except asyncio.TimeoutError:
            pass

    async def next_message(self, **match):
        return await self._next(self.messages, match)

    async def next_presence(self, **match):
        return await self._next(self.presences, match)

    @staticmethod
    async def _next(queue: asyncio.Queue, match: dict):
        """Next stanza whose attributes (from, type...) are ``match``."""

        async def wait():
            while True:
                stanza = await queue.get()
                if all(_attr(stanza, key) == value for key, value in match.items()):
                    return stanza

        return await asyncio.wait_for(wait(), TIMEOUT)


def _attr(stanza, key: str) -> str:
    key = key.rstrip("_")
    value = stanza.xml.attrib.get(key)
    if key == "type" and value is None and stanza.xml.tag.endswith("presence"):
        return "available"
    return value
