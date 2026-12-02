import enum
import xml.etree.ElementTree as ET
from uuid import uuid4
from xml.sax.saxutils import escape

XML_NS = "http://www.w3.org/XML/1998/namespace"


class Namespaces(enum.Enum):
    """
    Defines the available namespaces in the protocol.
    """

    XMLSTREAM = "http://etherx.jabber.org/streams"
    CLIENT = "jabber:client"
    SERVER = "jabber:server"


class Stream(ET.Element):
    class Namespaces(enum.Enum):
        XMLSTREAM = "http://etherx.jabber.org/streams"
        CLIENT = "jabber:client"
        SERVER = "jabber:server"

    def __init__(
        self,
        id=None,
        from_=None,
        to=None,
        version="1.0",
        xml_lang="en",
        xmlns=Namespaces.CLIENT.value,
    ):
        if not id:
            id = str(uuid4())

        attrib = {
            k: v
            for k, v in (
                ("id", id),
                ("from", from_),
                ("to", to),
                ("version", version),
                ("xml:lang", xml_lang),
                ("xmlns", xmlns),
            )
            if v is not None
        }

        attrib["xmlns:stream"] = Namespaces.XMLSTREAM.value

        super().__init__("stream:stream", attrib)

    def open_tag(self) -> bytes:
        tag = f"<{self.tag}"
        for a in self.attrib:
            # Some values come from the peer (e.g. the 'from' of its stream header)
            tag += f" {a}='{escape(str(self.attrib[a]), {chr(39): '&apos;'})}'"
        tag += ">"
        return tag.encode()

    @staticmethod
    def responseStream(attrs, server: bool = False, from_: str = None):
        """
        Response stream header to the one received with the attributes ``attrs``
        (RFC 6120 §4.7). The attribute names can be (namespace, name) tuples, as
        given by SAX, or strings in Clark notation, as stored by the XML parser.

        ``from_`` sets the 'from' of the response (by default, the 'to' received).
        """
        attrs = dict(attrs)

        def attr(name, namespace=None):
            clark = f"{{{namespace}}}{name}" if namespace else name
            return attrs.get((namespace, name), attrs.get(clark))

        stream = Stream(
            id=str(uuid4()),
            from_=from_ or attr("to"),
            to=attr("from"),
            version=attr("version") or "1.0",
            xml_lang=attr("lang", XML_NS),
            xmlns=Namespaces.SERVER.value if server else Namespaces.CLIENT.value,
        )

        return stream.open_tag()
