import asyncio
import xml.etree.ElementTree as ET
from typing import Union
from uuid import uuid4
from xml.etree.ElementTree import Element

import loguru

from pyjabber.features.presence.Enums import PresenceShow, PresenceType
from pyjabber.features.presence.PresenceMixin import PresenceMixin
from pyjabber.features.presence.PresenceRemoteMixin import PresenceRemoteMixin
from pyjabber.features.presence.Wrappers import (
    PIMType,
    PresenceInternalMessage,
    ResourcePresence,
)
from pyjabber.network.ConnectionManager import ConnectionManager
from pyjabber.plugins.roster.Roster import Roster
from pyjabber.queues.NewConnection import NewConnectionWrapper
from pyjabber.queues.QueueManager import QueueName, get_queue
from pyjabber.stanzas.IQ import IQ
from pyjabber.stream.JID import JID
from pyjabber.stream.server.routing import is_local, route_remote
from pyjabber.utils.Singleton import singleton


@singleton
class Presence(PresenceMixin, PresenceRemoteMixin):
    _online_status: dict[str, dict[str, ResourcePresence]] = {}
    _pending: dict[JID, list[str]] = {}

    _lock = asyncio.Lock()
    _queue_task = None

    __slots__ = (
        "_handlers",
        "_connections",
        "_roster",
        "_connection_queue",
        "_internal_queue",
    )

    def __init__(self) -> None:
        self._handlers = {
            "subscribe": self._handle_subscribe,
            "subscribed": self._handle_subscribed,
            "unsubscribe": self._handle_unsubscribe,
            "unsubscribed": self._handle_unsubscribed,
            "unavailable": self._handle_global_presence,
            "INTERNAL": self._handle_lost_connection,
        }

        self._connections = ConnectionManager()
        self._connection_queue = get_queue(QueueName.CONNECTIONS)
        self._internal_queue = asyncio.Queue()

        self._roster = Roster()

    async def start(self):
        await self._load_pending_presence()
        async with self._lock:
            if self._queue_task:
                loguru.logger.warning(
                    "A queue handler task is already running for Presence."
                )
            else:
                self._queue_task = asyncio.create_task(self._internal_queue_handler())

    async def _internal_queue_handler(self):
        try:
            while True:
                res: PresenceInternalMessage = await self._internal_queue.get()
                try:
                    if res["type"] == PIMType.CLIENT:
                        await self._handle_lost_connection(JID(res["value"]), None)
                    else:
                        await self._handle_lost_connection_server(res["value"], None)
                except Exception:
                    loguru.logger.exception(f"Presence: error handling {res}")
        except asyncio.CancelledError:
            pass

    async def put(self, value):
        await self._internal_queue.put(value)

    def put_nowait(self, value):
        self._internal_queue.put_nowait(value)

    async def update_pending_presence(self):
        pass

    async def feed(self, jid: JID, element: Element):
        try:
            if "to" not in element.attrib:
                return await self._handle_global_presence(jid, element)
            else:
                presence_type = element.attrib.get("type")
                if presence_type:
                    return await self._handlers[presence_type](jid, element)
                else:
                    return await self._handle_directed_presence(jid, element)
        except Exception:
            loguru.logger.exception(f"Presence: error handling a presence from {jid}")

    async def _handle_subscribe(self, jid: JID, element: ET.Element):
        to_attrib = JID(element.attrib["to"])

        contact_id, contact_item = await self._roster.search_and_create_contact(
            jid, to_attrib.bare()
        )

        if contact_item.attrib.get("subscription") in ["to", "both"]:
            return ET.tostring(
                ET.Element(
                    "presence",
                    attrib={
                        "from": to_attrib.bare(),
                        "to": jid.bare(),
                        "id": element.attrib.get("id", str(uuid4())),
                        "type": "subscribed",
                    },
                )
            )

        new_item = contact_item
        if "ask" not in contact_item.attrib:
            new_item = contact_item.__copy__()
            new_item.attrib["ask"] = "subscribe"
            await self._roster.update_contact(jid, contact_id, new_item)

            petition = ET.tostring(
                ET.Element(
                    "presence",
                    attrib={
                        "from": jid.bare(),
                        "to": to_attrib.bare(),
                        "id": element.attrib.get("id", str(uuid4())),
                        "type": "subscribe",
                    },
                )
            )
            if not is_local(to_attrib.domain):
                await route_remote(petition)
            else:
                clients = await self._connections.get_transport_online(
                    JID(to_attrib.bare())
                )
                for client in clients:
                    client.transport.write(petition)
                if not clients:
                    # Delivered when the contact sends its initial presence.
                    await self._store_pending_presence(JID(to_attrib.bare()), petition)

        res = IQ(id_=element.attrib.get("id"), type_=IQ.TYPE.SET, to=jid.bare())
        query = ET.SubElement(res, "{jabber:iq:roster}query")
        query.append(new_item)

        for client in await self._connections.get_transport(JID(jid.bare())):
            client.transport.write(ET.tostring(res))

    async def _handle_subscribed(self, jid: JID, element: ET.Element):
        to_attrib = JID(element.attrib["to"]).bare()
        if not is_local(to_attrib):
            return await self._handle_subscribed_remote(jid, to_attrib, element)

        roster_push_sender: Union[None, ET.Element] = None
        roster_push_receiver: Union[None, ET.Element] = None

        roster_receiver = await self._roster.search_contact(JID(to_attrib), jid.bare())
        if not roster_receiver:
            return ET.tostring(
                ET.Element(
                    "presence",
                    attrib={
                        "from": to_attrib,
                        "to": jid.bare(),
                        "id": element.attrib.get("id", str(uuid4())),
                        "type": "unsubscribe",
                    },
                )
            )

        contact_id, contact_item = roster_receiver
        if contact_item.attrib.get("subscription") in ["none", "from"]:
            ask_attrib = contact_item.attrib.get("ask")
            if ask_attrib is None:
                return ET.tostring(
                    ET.Element(
                        "presence",
                        attrib={
                            "from": to_attrib,
                            "to": jid.bare(),
                            "id": element.attrib.get("id", str(uuid4())),
                            "type": "unsubscribe",
                        },
                    )
                )

            new_item = contact_item.__copy__()
            new_item.attrib.pop("ask")

            if contact_item.attrib.get("subscription") == "none":
                new_item.attrib["subscription"] = "to"
            else:
                new_item.attrib["subscription"] = "both"

            await self._roster.update_contact(JID(to_attrib), contact_id, new_item)
            roster_push_receiver = new_item

        roster_sender = await self._roster.search_and_create_contact(jid, to_attrib)

        contact_id, contact_item = roster_sender
        if contact_item.attrib.get("subscription") in ["none", "to"]:
            new_item = contact_item.__copy__()
            if contact_item.attrib.get("subscription") == "none":
                new_item.attrib["subscription"] = "from"
            else:
                new_item.attrib["subscription"] = "both"

            await self._roster.update_contact(jid, contact_id, new_item)
            roster_push_sender = new_item

        if roster_push_receiver is not None:
            for receiver in await self._connections.get_transport(JID(to_attrib)):
                res = IQ(to=str(receiver.jid), type_=IQ.TYPE.SET)
                query = ET.SubElement(res, "{jabber:iq:roster}query")
                query.append(roster_push_receiver)
                receiver.transport.write(ET.tostring(res))

        if roster_push_sender is not None:
            for sender in await self._connections.get_transport(JID(jid.bare())):
                res = IQ(to=str(sender.jid), type_=IQ.TYPE.SET)
                query = ET.SubElement(res, "{jabber:iq:roster}query")
                query.append(roster_push_sender)
                sender.transport.write(ET.tostring(res))

        if roster_push_receiver is not None:
            # RFC 6121 §3.1.5-3.1.6: deliver the approval to the subscriber, followed by
            # the current presence of each available resource of the approving contact.
            approval = ET.tostring(
                ET.Element(
                    "presence",
                    attrib={
                        "from": jid.bare(),
                        "to": to_attrib,
                        "id": element.attrib.get("id", str(uuid4())),
                        "type": "subscribed",
                    },
                )
            )
            available = await self._available_resources(jid)
            for client in await self._connections.get_transport_online(JID(to_attrib)):
                client.transport.write(approval)
                for resource, presence in available.items():
                    client.transport.write(
                        self._presence_stanza(
                            JID(user=jid.user, domain=jid.domain, resource=resource),
                            client.jid,
                            presence,
                        )
                    )

        return None

    async def _handle_unsubscribe(self, jid: JID, element: ET.Element):
        to_attrib = JID(element.attrib["to"]).bare()
        if not is_local(to_attrib):
            # The roster of the contact is kept by its server
            await self._update_own_item(jid, to_attrib, {"both": "from", "to": "none"})
            await self._forward_subscription(jid, to_attrib, element, "unsubscribe")
            return None

        roster_push_sender: Union[None, ET.Element] = None
        roster_push_receiver: Union[None, ET.Element] = None

        roster_receiver = await self._roster.search_contact(JID(to_attrib), jid.bare())
        if not roster_receiver:
            return ET.tostring(
                ET.Element(
                    "presence",
                    attrib={
                        "from": to_attrib,
                        "to": jid.bare(),
                        "id": element.attrib.get("id", str(uuid4())),
                        "type": "unsubscribed",
                    },
                )
            )

        contact_id, contact_item = roster_receiver
        if contact_item.attrib.get("subscription") in ["both", "from"]:
            new_item = contact_item.__copy__()
            new_item.attrib.pop("ask", None)

            if contact_item.attrib.get("subscription") == "both":
                new_item.attrib["subscription"] = "to"
            else:
                new_item.attrib["subscription"] = "none"

            await self._roster.update_contact(JID(to_attrib), contact_id, new_item)
            roster_push_receiver = new_item

        roster_sender = await self._roster.search_and_create_contact(
            JID(jid.bare()), to_attrib
        )

        contact_id, contact_item = roster_sender
        if contact_item.attrib.get("subscription") in ["both", "to"]:
            new_item = contact_item.__copy__()

            if contact_item.attrib.get("subscription") == "both":
                new_item.attrib["subscription"] = "from"
            else:
                new_item.attrib["subscription"] = "none"

            await self._roster.update_contact(JID(jid.bare()), contact_id, new_item)
            roster_push_sender = new_item

        if roster_push_receiver is not None:
            clients_receiver = await self._connections.get_transport(JID(to_attrib))
            if not isinstance(clients_receiver, list):
                clients_receiver = [clients_receiver]

            for receiver in clients_receiver:
                res = IQ(to=str(receiver.jid), type_=IQ.TYPE.SET)
                query = ET.SubElement(res, "{jabber:iq:roster}query")
                query.append(roster_push_receiver)
                receiver.transport.write(ET.tostring(res))

        if roster_push_sender is not None:
            clients_sender = await self._connections.get_transport(JID(jid.bare()))
            if not isinstance(clients_sender, list):
                clients_sender = [clients_sender]

            for sender in clients_sender:
                res = IQ(to=str(sender.jid), type_=IQ.TYPE.SET)
                query = ET.SubElement(res, "{jabber:iq:roster}query")
                query.append(roster_push_sender)
                sender.transport.write(ET.tostring(res))

        # RFC 6121 §3.2.3/§3.3.3: the contact is told too
        await self._forward_subscription(jid, to_attrib, element, "unsubscribe")

        return None

    async def _handle_unsubscribed(self, jid: JID, element: ET.Element):
        to_attrib = JID(element.attrib["to"]).bare()

        roster_push_sender: Union[None, ET.Element] = None
        roster_push_receiver: Union[None, ET.Element] = None

        roster_receiver = await self._roster.search_contact(JID(to_attrib), jid.bare())
        if roster_receiver:
            contact_id, contact_item = roster_receiver
            # also a denied request: subscription "none"/"from" with ask="subscribe"
            if (
                contact_item.attrib.get("subscription") in ["to", "both"]
                or "ask" in contact_item.attrib
            ):
                new_item = contact_item.__copy__()
                new_item.attrib.pop("ask", None)

                if contact_item.attrib.get("subscription") in ["both", "from"]:
                    new_item.attrib["subscription"] = "from"
                else:
                    new_item.attrib["subscription"] = "none"

                await self._roster.update_contact(JID(to_attrib), contact_id, new_item)
                roster_push_receiver = new_item

        roster_sender = await self._roster.search_and_create_contact(
            JID(jid.bare()), to_attrib
        )

        contact_id, contact_item = roster_sender
        if contact_item.attrib.get("subscription") in ["from", "both"]:
            new_item = contact_item.__copy__()
            if contact_item.attrib.get("subscription") == "both":
                new_item.attrib["subscription"] = "to"
            else:
                new_item.attrib["subscription"] = "none"

            await self._roster.update_contact(JID(jid.bare()), contact_id, new_item)
            roster_push_sender = new_item

        if roster_push_receiver is not None:
            clients_receiver = await self._connections.get_transport(JID(to_attrib))
            if not isinstance(clients_receiver, list):
                clients_receiver = [clients_receiver]

            for receiver in clients_receiver:
                res = IQ(to=str(receiver.jid), type_=IQ.TYPE.SET)
                query = ET.SubElement(res, "{jabber:iq:roster}query")
                query.append(roster_push_receiver)
                receiver.transport.write(ET.tostring(res))

        if roster_push_sender is not None:
            clients_sender = await self._connections.get_transport(JID(jid.bare()))
            if not isinstance(clients_sender, list):
                clients_sender = [clients_sender]

            for sender in clients_sender:
                res = IQ(to=str(sender.jid), type_=IQ.TYPE.SET)
                query = ET.SubElement(res, "{jabber:iq:roster}query")
                query.append(roster_push_sender)
                sender.transport.write(ET.tostring(res))

        # RFC 6121 §3.2.3/§3.3.3: the contact is told too
        await self._forward_subscription(jid, to_attrib, element, "unsubscribed")

        return None

    async def _forward_subscription(
        self, jid: JID, to: str, element: ET.Element, type_: str
    ):
        """Delivers a subscription presence from ``jid`` to the contact ``to``."""
        presence = ET.tostring(
            ET.Element(
                "presence",
                attrib={
                    "from": jid.bare(),
                    "to": to,
                    "id": element.attrib.get("id", str(uuid4())),
                    "type": type_,
                },
            )
        )
        if not is_local(to):
            await route_remote(presence)
            return
        for client in await self._connections.get_transport_online(JID(to)):
            client.transport.write(presence)

    async def _handle_global_presence(self, jid: JID, element: ET.Element):
        show = next(
            (
                c.text
                for c in element
                if c.tag == "{jabber:client}show"
                and c.text in [i.value for i in PresenceShow]
            ),
            None,
        )
        status = next(
            (c.text for c in element if c.tag == "{jabber:client}status"), None
        )
        try:
            priority = next(
                (
                    int(c.text or 0)
                    for c in element
                    if c.tag == "{jabber:client}priority"
                ),
                0,
            )
        except (TypeError, ValueError):
            priority = 0

        resource_presence_old = await self._get_present_online(jid)
        type_presence = element.attrib.get("type")

        if type_presence is None or type_presence == PresenceType.AVAILABLE.value:
            await self._update_present_online(
                jid,
                {
                    "presence_type": PresenceType.AVAILABLE,
                    "show": show,
                    "status": status,
                    "priority": priority,
                },
            )

            await self._connections.online(jid)

        elif type_presence == PresenceType.UNAVAILABLE.value:
            await self._update_present_online(
                jid,
                {
                    "presence_type": PresenceType.UNAVAILABLE,
                    "show": show,
                    "status": status,
                    "priority": priority,
                },
            )
            await self._connections.offline(jid)

        else:
            loguru.logger.error(
                "Malformed presence type. Not in <available | unavailable>"
            )
            raise Exception

        new_presence = await self._get_present_online(jid)
        await self._broadcast_presence(jid, new_presence)

        initial = resource_presence_old is None or (
            resource_presence_old.get("presence_type") == PresenceType.UNAVAILABLE
        )
        if initial and new_presence["presence_type"] == PresenceType.AVAILABLE:
            await self._initial_presence_broadcast(jid)
            # XEP-0160: the messages stored while offline are delivered after the
            # initial presence, once the resource is online.
            await self._connection_queue.put(NewConnectionWrapper(jid))

    async def _handle_lost_connection_server(self, host: str, element: Element):
        pass

    async def _handle_lost_connection(self, jid: JID, element: Union[Element, None]):
        """
        A client connection was closed (with or without an unavailable presence):
        forget that resource and, if it was available, tell the subscribers.
        """
        # Authentication can succeed before the client binds a resource.
        if jid.resource is None:
            return

        resource_presence = await self._remove_present_online(jid)
        if (
            resource_presence
            and resource_presence.get("presence_type") == PresenceType.AVAILABLE
        ):
            await self._broadcast_presence(jid, None)

    async def _handle_directed_presence(self, jid: JID, element: ET.Element):
        to = JID(element.attrib.get("to"))
        if str(jid) != element.attrib.get("from", None):
            element.attrib["from"] = str(jid)

        if is_local(to.domain):
            for client in await self._connections.get_transport_online(JID(to.bare())):
                client.transport.write(ET.tostring(element))
        else:
            await route_remote(element)

    async def _update_own_item(
        self, jid: JID, contact: str, transitions: dict, drop_ask: bool = False
    ) -> Union[ET.Element, None]:
        """
        Changes the subscription of ``contact`` in the roster of ``jid`` following
        ``transitions`` (current -> new) and pushes the item to the resources of
        ``jid`` (RFC 6121 §2.1.6). Returns the new item, None if nothing changed.
        """
        contact_id, item = await self._roster.search_and_create_contact(
            JID(jid.bare()), contact
        )
        subscription = item.attrib.get("subscription", "none")
        new_item = item.__copy__()
        changed = False
        if subscription in transitions:
            new_item.attrib["subscription"] = transitions[subscription]
            changed = True
        if drop_ask and "ask" in new_item.attrib:
            new_item.attrib.pop("ask")
            changed = True
        if not changed:
            return None

        await self._roster.update_contact(JID(jid.bare()), contact_id, new_item)
        await self._roster._roster_push(JID(jid.bare()), new_item)
        return new_item

    async def _handle_subscribed_remote(self, jid: JID, to: str, element: ET.Element):
        """
        A local user approves the subscription request of a remote one
        (RFC 6121 §3.1.5): the approval and the presence of each available
        resource of the local user go to the remote server.
        """
        await self._update_own_item(jid, to, {"none": "from", "to": "both"})
        await self._forward_subscription(jid, to, element, "subscribed")

        for resource, presence in (await self._available_resources(jid)).items():
            await route_remote(
                self._presence_stanza(
                    JID(user=jid.user, domain=jid.domain, resource=resource),
                    JID(to),
                    presence,
                )
            )
        return None
