import asyncio
from typing import Dict, List, Optional, Union
from uuid import uuid4
from xml.etree import ElementTree as ET

from pyjabber.network.ConnectionManager import ConnectionManager
from pyjabber.queues.FailedRemoteConnection import FailedRemoteConnectionWrapper
from pyjabber.queues.NewConnection import NewConnectionWrapper
from pyjabber.queues.PendingMessage import PendingMessageWrapper
from pyjabber.queues.QueueManager import QueueName, get_queue
from pyjabber.stanzas.error import StanzaError as SE
from pyjabber.stream.JID import JID
from pyjabber.utils import ClarkNotation as CN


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
    remote_pending_stanzas: Dict[str, List[bytes]] = {}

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
                    transport = await connection_manager.get_server_transport_host(host)
                    if transport and host in remote_pending_stanzas:
                        for stanza_bytes in remote_pending_stanzas.pop(host):
                            transport.write(stanza_bytes)

            elif isinstance(result, PendingMessageWrapper):
                jid = result.jid
                payload = result.payload

                if result.is_external:
                    host = result.external_host
                    if host not in remote_pending_stanzas:
                        # The stream may have been negotiated since the stanza
                        # was queued.
                        transport = await connection_manager.get_server_transport_host(
                            host
                        )
                        if transport:
                            transport.write(payload)
                            continue

                        remote_pending_stanzas[host] = []
                        await s2s_queue.put(host)  # Connect to the remote server

                    remote_pending_stanzas[host].append(payload)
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

                for payload in remote_pending_stanzas.pop(host, []):
                    bounce = _bounce(payload, error_type, condition)
                    if bounce is None:
                        continue
                    for client in await connection_manager.get_transport_online(
                        JID(bounce.attrib["to"])
                    ):
                        client.transport.write(ET.tostring(bounce))

    except asyncio.CancelledError:
        pass


def _bounce(payload: bytes, error_type: str, condition: str) -> Optional[ET.Element]:
    """
    Error stanza that returns ``payload`` to its local sender (RFC 6120 §8.3).

    Only messages and IQ requests are returned: an error is never answered with
    another error (§8.3.1), IQ results need no answer and presences are dropped.
    """
    stanza = ET.fromstring(payload)
    _, kind = CN.break_down(stanza.tag)
    type_ = stanza.attrib.get("type")
    if kind == "message":
        if type_ == "error":
            return None
    elif kind != "iq" or type_ not in ("get", "set"):
        return None

    sender = stanza.attrib.get("from")
    if not sender or "@" not in sender.split("/", 1)[0]:
        return None  # no local user to return it to (e.g. sent by the server)

    CN.update_namespace("jabber:client", stanza)
    stanza.attrib.setdefault("id", str(uuid4()))
    return SE.error_stanza(stanza, error_type, condition, "jabber:client")
