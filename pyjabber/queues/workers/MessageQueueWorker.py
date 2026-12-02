import asyncio
from typing import Dict, List, Union
from uuid import uuid4
from xml.etree import ElementTree as ET

from pyjabber.network.ConnectionManager import ConnectionManager
from pyjabber.queues.FailedRemoteConnection import FailedRemoteConnectionWrapper
from pyjabber.queues.NewConnection import NewConnectionWrapper
from pyjabber.queues.PendingMessage import PendingMessageWrapper
from pyjabber.queues.QueueManager import QueueName, get_queue
from pyjabber.stream.JID import JID
from pyjabber.utils import ClarkNotation as CN

STANZAS_NS = "urn:ietf:params:xml:ns:xmpp-stanzas"


async def queue_worker():
    """
    Returns a coroutine that watches two different queues: one
    for new connections and another for new messages.

    - For the new connections queue, the worker checks if there are any pending
      messages in the buffer for the new connection's JID. If so, it processes
      them.
    - For the new messages queue, the worker directly enqueues incoming
      messages into the pending messages buffer.
    """
    local_pending_stanzas: Dict[str, List[bytes]] = {}
    remote_pending_stanzas: Dict[str, List[tuple[JID, bytes]]] = {}

    connection_manager = ConnectionManager()

    con_queue = get_queue(QueueName.CONNECTIONS)
    msg_queue = get_queue(QueueName.MESSAGES)
    s2s_queue = get_queue(QueueName.SERVERS)

    try:
        while True:
            con_task = asyncio.create_task(con_queue.get())
            msg_task = asyncio.create_task(msg_queue.get())

            done, pending = await asyncio.wait(
                [con_task, msg_task], return_when=asyncio.FIRST_COMPLETED
            )

            for task in pending:
                task.cancel()

            result: Union[
                NewConnectionWrapper,
                PendingMessageWrapper,
                FailedRemoteConnectionWrapper,
            ] = done.pop().result()

            while done:
                item = done.pop().result()
                if isinstance(item, NewConnectionWrapper):
                    await con_queue.put(item)
                else:
                    await msg_queue.put(item)

            if isinstance(result, NewConnectionWrapper):
                if result.client:
                    # A resource sent its initial presence: deliver, in order, the
                    # messages kept for it (full JID) and for its account (bare JID).
                    jid: JID = result.value
                    clients = await connection_manager.get_transport_online(jid)
                    if clients:
                        for key in dict.fromkeys((str(jid), jid.bare())):
                            for stanza_bytes in local_pending_stanzas.pop(key, []):
                                for client in clients:
                                    client.transport.write(stanza_bytes)

                else:
                    host = result.value
                    transport = await connection_manager.get_server_transport_host(
                        host
                    )
                    if transport and host in remote_pending_stanzas:
                        for _, stanza_bytes in remote_pending_stanzas.pop(host):
                            transport.write(stanza_bytes)

            elif isinstance(result, PendingMessageWrapper):
                jid = result.jid
                payload = result.payload

                if result.is_external:
                    if jid.domain not in remote_pending_stanzas:
                        remote_pending_stanzas[jid.domain] = []
                        await s2s_queue.put(
                            jid.domain
                        )  # Put remote host on connection queue

                    remote_pending_stanzas[jid.domain].append((jid, payload))
                else:
                    if str(jid) not in local_pending_stanzas:
                        local_pending_stanzas[str(jid)] = []
                    local_pending_stanzas[str(jid)].append(payload)

            else:  # FailedRemoteConnectionWrapper
                # RFC 6120 §8.3: return each message to its sender as an error.
                host = result.value
                if result.reason == "remote-server-not-found":
                    error_type, condition = "cancel", "remote-server-not-found"
                else:
                    error_type, condition = "wait", "service-unavailable"

                for jid, payload in remote_pending_stanzas.pop(host, []):
                    stanza = ET.fromstring(payload)
                    sender = stanza.attrib.get("from")
                    if not sender:
                        continue
                    CN.update_namespace("jabber:client", stanza)
                    stanza.attrib["from"] = str(jid)
                    stanza.attrib["to"] = sender
                    stanza.attrib["type"] = "error"
                    stanza.attrib.setdefault("id", str(uuid4()))
                    error = ET.SubElement(
                        stanza, "{jabber:client}error", attrib={"type": error_type}
                    )
                    ET.SubElement(error, f"{{{STANZAS_NS}}}{condition}")

                    bounce = ET.tostring(stanza)
                    for client in await connection_manager.get_transport_online(
                        JID(sender)
                    ):
                        client.transport.write(bounce)

    except asyncio.CancelledError:
        pass
