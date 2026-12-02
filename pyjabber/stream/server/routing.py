"""Routing of stanzas to remote servers (S2S)."""

from typing import Union
from xml.etree import ElementTree as ET

from pyjabber import AppConfig
from pyjabber.network.ConnectionManager import ConnectionManager
from pyjabber.queues.PendingMessage import PendingMessageWrapper
from pyjabber.queues.QueueManager import QueueName, get_queue
from pyjabber.stream.JID import domain_of
from pyjabber.utils import ClarkNotation as CN


def is_local(address: str) -> bool:
    """
    Whether the JID (or domain) ``address`` is served by this server: one of its
    domains or one of its services (e.g. "pubsub.$" -> pubsub.<host>).
    """
    config = AppConfig.app_config
    domain = domain_of(address)
    if domain in config.domains:
        return True
    return any(
        domain == service.replace("$", config.host) for service in config.items or {}
    )


async def route_remote(element: Union[ET.Element, bytes]) -> None:
    """
    Sends a stanza to the remote server of its 'to' (RFC 6120 §10.4.3).

    The stanza goes through the negotiated outgoing stream to that server. If there
    is none, it waits in the message queue while the connection is made, and it is
    returned to its sender as an error if the connection fails.
    """
    if isinstance(element, bytes):
        element = ET.fromstring(element)

    # Between servers the stanzas are in the jabber:server namespace
    CN.update_namespace("jabber:server", element)

    domain = domain_of(element.attrib["to"])
    payload = ET.tostring(element)

    transport = await ConnectionManager().get_server_transport_host(domain)
    if transport is not None:
        transport.write(payload)
    else:
        await get_queue(QueueName.MESSAGES).put(
            PendingMessageWrapper(jid=None, payload=payload, external_host=domain)
        )
