import xml.etree.ElementTree as ET

from loguru import logger

from pyjabber.stanzas.error import StanzaError as SE
from pyjabber.stream.handlers.StanzaHandler import StanzaHandler
from pyjabber.stream.JID import JID, domain_of
from pyjabber.stream.server import dialback
from pyjabber.stream.server.routing import is_local, route_remote
from pyjabber.utils import ClarkNotation as CN

PING = "{urn:xmpp:ping}ping"


class StanzaServerIncomingHandler(StanzaHandler):
    """
    Stanzas received from an authenticated remote server, for local entities.

    The answers (IQ results and errors, presence probes...) go back through the
    stream that this server opens to the remote one: S2S streams are unidirectional.
    """

    def __init__(self, transport) -> None:
        super().__init__(transport)
        self._remote_host = None

        self._functions = {
            "{jabber:server}iq": self.handle_iq,
            "{jabber:server}message": self.handle_msg,
            "{jabber:server}presence": self.handle_pre,
        }

    async def start(self):
        self._remote_host = await self._connections.get_server_incoming_host(
            self._peername
        )

    async def feed(self, element: ET.Element):
        if element.tag == dialback.RESULT:
            # Dialback for another domain on the same stream (XEP-0220 §2.5,
            # multiplexing) is not supported: refused with a dialback error
            # (§2.4), which does not close the stream.
            logger.info(
                f"Dialback for <{element.attrib.get('from')}> refused on the stream "
                f"of <{self._remote_host}>"
            )
            self._transport.write(
                dialback.result_answer(
                    element.attrib.get("to", ""),
                    element.attrib.get("from", ""),
                    "error",
                    "not-acceptable",
                )
            )
            return

        handler = self._functions.get(element.tag)
        if handler is None:
            logger.warning(
                f"Unsupported element <{element.tag}> from <{self._remote_host}>"
            )
            return await self._stream_error("unsupported-stanza-type")

        # RFC 6120 §8.1.1.2 and §8.1.2.2: the remote server can only send stanzas
        # from its own domain, to a domain of this server.
        from_ = element.attrib.get("from")
        to = element.attrib.get("to")
        if not from_ or domain_of(from_) != self._remote_host:
            logger.warning(f"Stanza from <{from_}> sent by <{self._remote_host}>")
            return await self._stream_error("invalid-from")
        if not to:
            return await self._stream_error("improper-addressing")
        if not is_local(to):
            logger.warning(f"Stanza to <{to}> sent by <{self._remote_host}>")
            return await self._stream_error("host-unknown")

        try:
            await handler(element)
        except Exception:
            # A wrong stanza must not stop the stream of the remote server
            logger.exception(f"Error handling a stanza from <{self._remote_host}>")

    async def _stream_error(self, condition: str):
        self._transport.write(SE.stream_error(condition))
        await self._connections.close_server_incoming(self._peername)

    async def handle_msg(self, element: ET.Element):
        """Deliver a message received from a remote server to the local user."""
        try:
            jid = JID(element.attrib["to"])
        except ValueError:
            return  # addressed to the server itself: nothing to do with it
        # Local clients speak the jabber:client namespace.
        CN.update_namespace("jabber:client", element)
        await self.deliver_local_message(jid, element)

    async def handle_iq(self, element: ET.Element):
        """
        IQs from remote entities (RFC 6120 §10.5.3):

        - to the full JID of a local user: delivered to that resource.
        - to the server or to a bare JID: answered by the server (XEP-0199 ping;
          anything else is not available to remote entities).
        """
        to = element.attrib["to"]
        type_ = element.attrib.get("type")
        request = type_ in ("get", "set")

        if "/" in to and "@" in to.split("/", 1)[0]:
            clients = await self._connections.get_transport_online(JID(to))
            if clients:
                CN.update_namespace("jabber:client", element)
                clients[0].transport.write(ET.tostring(element))
            elif request:
                await self._reply_error(element, "cancel", "service-unavailable")
            return

        if not request:
            return  # results and errors are not answered (RFC 6120 §8.2.3)

        if "@" not in to and len(element) == 1 and element[0].tag == PING:
            result = ET.Element(
                "{jabber:server}iq",
                attrib={"from": to, "to": element.attrib["from"], "type": "result"},
            )
            if "id" in element.attrib:
                result.attrib["id"] = element.attrib["id"]
            await route_remote(result)
            return

        await self._reply_error(element, "cancel", "service-unavailable")

    async def _reply_error(self, element: ET.Element, error_type: str, condition: str):
        await route_remote(
            SE.error_stanza(element, error_type, condition, "jabber:server")
        )

    async def handle_pre(self, element: ET.Element):
        await self._presenceManager.feed_remote(element)
