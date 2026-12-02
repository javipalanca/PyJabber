from enum import Enum
from xml.etree import ElementTree as ET

from pyjabber import AppConfig
from pyjabber.stanzas.IQ import IQ
from pyjabber.stream.JID import JID

STANZAS_NS = "urn:ietf:params:xml:ns:xmpp-stanzas"
PUBSUB_ERRORS_NS = "http://jabber.org/protocol/pubsub#errors"


def _error(type_: str, condition: str, pubsub: str = None, text: str = None) -> str:
    xml = f"<error type='{type_}'><{condition} xmlns='{STANZAS_NS}'/>"
    if pubsub:
        xml += f"<{pubsub} xmlns='{PUBSUB_ERRORS_NS}'/>"
    if text:
        xml += f"<text xmlns='{STANZAS_NS}'>{text}</text>"
    return xml + "</error>"


class ErrorType(Enum):
    INVALID_JID = _error("modify", "bad-request", pubsub="invalid-jid")
    CONFLICT = _error("auth", "conflict")
    MORE_THAT_ONE_OP = _error(
        "modify",
        "bad-request",
        text="You can only send one main PubSub operation for each IQ reques.",
    )
    NOT_ACCEPTABLE = _error("auth", "not-acceptable", pubsub="nodeid-required")
    ITEM_NOT_FOUND = _error("cancel", "item-not-found")
    FORBIDDEN = _error("auth", "forbidden")
    PENDING_SUBSCRIPTION = _error(
        "auth", "not-authorized", pubsub="pending-subscription"
    )
    SUBID_REQUIRED = _error("modify", "bad-request", pubsub="subid-required")
    NODEID_REQUIRED = _error("modify", "bad-request", pubsub="nodeid-required")
    ITEM_REQUIRED = _error("modify", "bad-request", pubsub="item-required")
    INVALID_SUBID = _error("modify", "not-acceptable", pubsub="invalid-subid")
    NOT_SUBSCRIBED = _error("cancel", "unexpected-request", pubsub="not-subscribed")
    NODE_FULL = _error("cancel", "conflict", pubsub="node-full")
    INVALID_PAYLOAD = _error("modify", "bad-request", pubsub="invalid-payload")
    PAYLOAD_REQUIRED = _error("modify", "bad-request", pubsub="payload-required")
    BAD_REQUEST = _error("modify", "bad-request")
    FEATURE_NOT_IMPLEMENTED = _error("cancel", "feature-not-implemented")
    INTERNAL_SERVER_ERROR = _error("wait", "internal-server-error")


def error_response(element: ET.Element, jid: JID, error: ErrorType):
    iq_res = IQ(
        type_=IQ.TYPE.ERROR,
        from_=AppConfig.app_config.host,
        to=str(jid),
        id_=element.attrib.get("id"),
    )
    auth_error = ET.fromstring(error.value)
    iq_res.append(auth_error)
    return ET.tostring(iq_res)
