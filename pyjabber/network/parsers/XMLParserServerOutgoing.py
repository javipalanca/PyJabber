from xml.etree import ElementTree as ET

from pyjabber import AppConfig
from pyjabber.network.parsers.XMLParser import STREAM_ELEMENT, XMLParser
from pyjabber.stream.handlers.ServerStanzaHandler import ServerStanzaHandler
from pyjabber.stream.negotiators.ServerStreamNegotiator import StreamServerNegotiator
from pyjabber.stream.utils import Stream
from pyjabber.utils import ClarkNotation as CN


class XMLParserServerOutgoing(XMLParser):
    """
    Parser of a stream opened by this server to a remote one (S2S, initiating side).

    The initiating entity opens the stream: the stream header is sent on creation,
    and again on every stream restart (after STARTTLS and SASL, see ``reset_stack``).
    """

    def __init__(self, transport, protocol, host):
        self._host = host
        # 'id' of the last stream header of the remote server (Server Dialback
        # keys depend on it)
        self.remote_stream_id = None
        super().__init__(
            transport, protocol, StreamServerNegotiator, ServerStanzaHandler
        )

        self._initial_stream()

    @property
    def remote_host(self) -> str:
        return self._host

    def startElementNS(self, name, qname, attrs):
        if self._closed:
            return

        if name == STREAM_ELEMENT and not self._stack:
            self.remote_stream_id = dict(attrs).get((None, "id"))

        elem = ET.Element(
            CN.clark_from_tuple(name),
            attrib={
                CN.clark_from_tuple(key): item for key, item in dict(attrs).items()
            },
        )

        self._stack.append(elem)

    def _close_stream(self) -> None:
        self._protocol.close_stream()

    def reset_stack(self) -> None:
        super().reset_stack()
        self._initial_stream()

    def _initial_stream(self):
        initial_stream = Stream.Stream(
            from_=AppConfig.app_config.host,
            to=self._host,
            xmlns=Stream.Namespaces.SERVER.value,
            dialback=AppConfig.app_config.s2s_dialback,
        )

        initial_stream = initial_stream.open_tag()
        self._transport.write(initial_stream)
