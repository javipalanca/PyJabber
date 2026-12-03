from xml.etree import ElementTree as ET

from pyjabber import AppConfig
from pyjabber.utils import ClarkNotation as CN

"""
<stanza-kind from='intended-recipient' to='sender' type='error'>
    [OPTIONAL to include sender XML here]
    <error [by='error-generator'] type='error-type'>
       <defined-condition xmlns='urn:ietf:params:xml:ns:xmpp-stanzas'/>
        [<text xmlns='urn:ietf:params:xml:ns:xmpp-stanzas'
            xml:lang='langcode'>
        OPTIONAL descriptive text
        </text>]
        [OPTIONAL application-specific condition element]
    </error>
</stanza-kind>
"""


XMLNS = "urn:ietf:params:xml:ns:xmpp-stanzas"
STREAMS_NS = "urn:ietf:params:xml:ns:xmpp-streams"


def bad_request() -> bytes:  # pragma: no cover
    """
    <error type='modify'>
        <bad-request xmlns='urn:ietf:params:xml:ns:xmpp-stanzas'/>
    </error>
    """
    return f"<error type='modify'><bad-request xmlns='{XMLNS}'/></error>".encode()


def conflict_error(id: str) -> bytes:
    iq = ET.Element(
        "iq", attrib={"id": id, "type": "error", "from": AppConfig.app_config.host}
    )
    error = ET.SubElement(iq, "error", attrib={"type": "cancel"})
    ET.SubElement(
        error, "conflict", attrib={"xmlns": "urn:ietf:params:xml:ns:xmpp-stanzas"}
    )
    text = ET.SubElement(
        error, "text", attrib={"xmlns": "urn:ietf:params:xml:ns:xmpp-stanzas"}
    )
    text.text = "The requested username already exists"
    return ET.tostring(iq)


def feature_not_implemented(feature: str, namespace: str) -> bytes:  # pragma: no cover
    """
    <error type='cancel'>
        <feature-not-implemented
            xmlns='urn:ietf:params:xml:ns:xmpp-stanzas'/>
        <unsupported "
            f"xmlns='<<namespace>>' feature='<<feature>>'/>
    </error>
    """
    return (
        f"<error type='cancel'><feature-not-implemented xmlns='{XMLNS}'/>"
        f"<unsupported xmlns='{namespace}' feature='{feature}'/></error>"
    ).encode()


def invalid_xml() -> bytes:  # pragma: no cover
    """
    <stream:error>
        <invalid-xml
            xmlns='urn:ietf:params:xml:ns:xmpp-streams'/>
    </stream:error>
    </stream:stream>
    """
    return (
        f"<stream:error><invalid-xml xmlns='{XMLNS}'/></stream:error></stream:stream>"
    ).encode()


def internal_server_error() -> bytes:  # pragma: no cover
    """
    <stream:error>
        <internal-server-error
            xmlns='urn:ietf:params:xml:ns:xmpp-streams'/>
    </stream:error>
    """
    return (
        f"<stream:error><internal-server-error xmlns='{STREAMS_NS}'/></stream:error>"
    ).encode()


def item_not_found() -> bytes:  # pragma: no cover
    """
    <error type='cancel'>
        <item-not-found xmlns='urn:ietf:params:xml:ns:xmpp-stanzas'/>
    </error>
    """
    return f"<error type='cancel'><item-not-found xmlns='{XMLNS}'/></error>".encode()


def not_acceptable(text: str = None) -> bytes:
    """
    <error type='modify'>
        <not-acceptable xmlns='urn:ietf:params:xml:ns:xmpp-stanzas'/>
        [<text xmlns='urn:ietf:params:xml:ns:xmpp-stanzas'>{ERROR MESSAGE}</text>]
    </error>
    """
    error = ET.Element("error", attrib={"type": "modify"})
    ET.SubElement(error, f"{{{XMLNS}}}not-acceptable")
    if text:
        ET.SubElement(error, f"{{{XMLNS}}}text").text = text
    return ET.tostring(error)


def not_authorized_sasl() -> bytes:  # pragma: no cover
    """
    <failure xmlns='urn:ietf:params:xml:ns:xmpp-sasl'>
        <not-authorized/>
    </failure>
    """
    return (
        b"<failure xmlns='urn:ietf:params:xml:ns:xmpp-sasl'><not-authorized/></failure>"
    )


def not_authorized() -> bytes:
    """
    <stream:error>
      <not-authorized xmlns='urn:ietf:params:xml:ns:xmpp-streams'/>
    </stream:error>
    """
    return (
        f"<stream:error><not-authorized xmlns='{STREAMS_NS}'/></stream:error>"
    ).encode()


def not_well_formed() -> bytes:
    """
    Implicit closes the connection
    """
    return (
        b"<stream:error>"
        b"<not-well-formed xmlns='urn:ietf:params:xml:ns:xmpp-streams'/>"
        b"</stream:error></stream:stream>"
    )


def service_unavaliable():  # pragma: no cover
    """
    <error type='cancel'>
        <service-unavailable
            xmlns='urn:ietf:params:xml:ns:xmpp-stanzas'/>
    </error>
    """
    return (
        f"<error type='cancel'><service-unavailable xmlns='{XMLNS}'/></error>".encode()
    )


def stream_error(condition: str) -> bytes:
    """
    Stream error (RFC 6120 §4.9) followed by the closing of the stream
    """
    return (
        f"<stream:error><{condition} xmlns='{STREAMS_NS}'/></stream:error>"
        "</stream:stream>"
    ).encode()


def error_stanza(
    stanza: ET.Element, error_type: str, condition: str, namespace: str
) -> ET.Element:
    """
    Error answer to ``stanza`` (RFC 6120 §8.3): the same stanza, from its recipient
    to its sender, with type 'error' and an <error/> child. ``namespace`` is the
    content namespace of the answer (jabber:client or jabber:server).
    """
    reply = ET.fromstring(ET.tostring(stanza))
    CN.update_namespace(namespace, reply)

    reply.attrib["to"] = stanza.attrib.get("from")
    if "to" in stanza.attrib:
        reply.attrib["from"] = stanza.attrib["to"]
    else:
        reply.attrib.pop("from", None)
    reply.attrib["type"] = "error"
    error = ET.SubElement(reply, f"{{{namespace}}}error", attrib={"type": error_type})
    ET.SubElement(error, f"{{{XMLNS}}}{condition}")
    return reply
