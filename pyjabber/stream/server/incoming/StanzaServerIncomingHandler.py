import xml.etree.ElementTree as ET

from pyjabber.stream.handlers.StanzaHandler import StanzaHandler
from pyjabber.stream.JID import JID
from pyjabber.utils import ClarkNotation as CN


class StanzaServerIncomingHandler(StanzaHandler):
    def __init__(self, buffer) -> None:
        super().__init__(buffer)

        self._functions = {
            "{jabber:server}iq": self.handle_iq,
            "{jabber:server}message": self.handle_msg,
            "{jabber:server}presence": self.handle_pre,
        }

    async def handle_iq(self, element: ET.Element):  # pragma: no cover
        return

    async def handle_pre(self, element: ET.Element):  # pragma: no cover
        pass

    async def handle_msg(self, element: ET.Element):
        """Deliver a message received from a remote server to the local user."""
        jid = JID(element.attrib["to"])
        # Local clients speak the jabber:client namespace.
        CN.update_namespace("jabber:client", element)
        await self.deliver_local_message(jid, element)
