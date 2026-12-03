import xml.etree.ElementTree as ET
from typing import TYPE_CHECKING, List, Tuple, Union

from sqlalchemy import delete, insert, select

from pyjabber.db.database import DB
from pyjabber.db.model import Model
from pyjabber.features.presence.Enums import (
    PresenceShow,
    PresenceShowWeights,
    PresenceType,
)
from pyjabber.features.presence.Wrappers import JIDPresence, ResourcePresence
from pyjabber.stream.JID import JID
from pyjabber.stream.server.routing import is_local, route_remote

if TYPE_CHECKING:
    from pyjabber.features.presence.PresenceFeature import Presence

    BaseClass = Presence
else:
    BaseClass = object


def _show(value) -> PresenceShow:
    if isinstance(value, PresenceShow):
        return value
    try:
        return PresenceShow(value)
    except ValueError:
        return PresenceShow.NONE


class PresenceMixin(BaseClass):
    async def _load_pending_presence(self):
        """
        Loads the pending presence subscriptions from database
        into memory.
        Used only in the first instance of Presence class.
        """
        async with await DB.connection_async() as con:
            query = select(Model.PendingSubs.c.jid, Model.PendingSubs.c.item)
            res = await con.execute(query)
            res = res.fetchall()
        async with self._lock:
            for jid, item in res:
                self._pending.setdefault(JID(jid).bare(), []).append(item)

    async def _store_pending_presence(self, jid: JID, raw_item: Union[str, bytes]):
        """Keeps a presence (e.g. a subscription request) for an offline user."""
        if isinstance(raw_item, bytes):
            raw_item = raw_item.decode()
        await self._insert_pending_presence(jid, raw_item)
        async with self._lock:
            self._pending.setdefault(jid.bare(), []).append(raw_item)

    @staticmethod
    async def _insert_pending_presence(jid: JID, raw_item: str):
        async with await DB.connection_async() as con:
            query = insert(Model.PendingSubs).values(
                {"jid": jid.bare(), "item": raw_item}
            )
            await con.execute(query)
            await con.commit()

    async def _delete_pending_presence(self, jid: JID):
        """
        Deletes all the pending presences of ``jid`` from both database and memory,
        once they have been delivered.
        """
        async with await DB.connection_async() as con:
            query = delete(Model.PendingSubs).where(
                Model.PendingSubs.c.jid == jid.bare()
            )
            await con.execute(query)
            await con.commit()
        async with self._lock:
            self._pending.pop(jid.bare(), None)

    def _most_priority(self, jid: JID) -> Union[None, Tuple[str, ResourcePresence]]:
        """
        Returns the resource with the max value in priority.
        In case of draw, it will select via its show status.
        """
        resources_presence: dict[str, ResourcePresence] = self._online_status.get(
            jid.bare(), None
        )
        if resources_presence is None:
            return None

        if not resources_presence:
            return None

        key_max, sub_dict_max = max(
            resources_presence.items(),
            key=lambda item: (
                item[1].get("priority") or 0,  # Priority (RFC 6121: default 0)
                # "show" is stored as the text of <show> ("chat", "away"...)
                PresenceShowWeights[_show(item[1].get("show"))],
            ),
        )

        return key_max, sub_dict_max

    def _message_resources(self, jid: JID) -> List[str]:
        """
        Resources that must receive a message addressed to the bare ``jid``.

        RFC 6121 §8.5.2.1: the available resources with the highest priority, excluding
        those with a negative priority. Several resources can share that priority, and
        all of them get the message. Returns an empty list if none is available.
        """
        resources = self._online_status.get(jid.bare()) or {}
        priorities = {
            resource: presence.get("priority") or 0
            for resource, presence in resources.items()
            if presence.get("presence_type") == PresenceType.AVAILABLE
            and (presence.get("priority") or 0) >= 0
        }
        if not priorities:
            return []
        top = max(priorities.values())
        return [res for res, priority in priorities.items() if priority == top]

    async def _get_present_online(self, jid: JID) -> Union[None, ResourcePresence]:
        """
        Returns the presence status for a given jid
        The JID MUST contain a resource.
        """
        if jid.resource is None:
            raise ValueError("<resource> attribute is None in jid parameter")

        async with self._lock:
            if (
                jid.bare() in self._online_status
                and jid.resource in self._online_status[jid.bare()]
            ):
                return self._online_status[jid.bare()][jid.resource]

        return None

    async def _get_present_online_list(self, jid: JID) -> dict[str, ResourcePresence]:
        """
        Returns the presence status list of resources for a given jid.
        """
        async with self._lock:
            return self._online_status.get(jid.bare(), {})

    async def _remove_present_online(self, jid: JID) -> Union[None, ResourcePresence]:
        """
        Remove the presence status for a given jid
        The JID MUST contain a resource.
        """
        if jid.resource is None:
            raise ValueError("<resource> attribute is None in jid parameter")

        async with self._lock:
            if jid.bare() in self._online_status:
                presence = self._online_status[jid.bare()].pop(jid.resource, None)
                return presence
            else:
                return None

    async def _get_pending_list(self, jid: JID) -> list[str]:
        """
        Returns the pending list of resources for a given jid.
        It can be with or without ``resource``
        """
        async with self._lock:
            return list(self._pending.get(jid.bare(), []))

    async def _update_present_online(
        self, jid: JID, new_presence: ResourcePresence
    ) -> None:
        """
        Updates the presence status for a given jid
        The JID MUST contain a resource.
        """
        if jid.resource is None:
            raise ValueError("<resource> attribute is None in jid parameter")

        async with self._lock:
            if jid.bare() in self._online_status:
                self._online_status[jid.bare()][jid.resource] = new_presence
            else:
                self._online_status[jid.bare()] = {}
                self._online_status[jid.bare()][jid.resource] = new_presence

    async def _update_presence_online_list(self, jid: JID) -> Union[None, JIDPresence]:
        pass

    async def _initial_presence_broadcast(self, jid: JID) -> None:
        """
        A resource became available (RFC 6121 §4.2): send it the current presence of
        the contacts it is subscribed to, and the requests received while offline.
        """
        client = await self._connections.get_transport(jid)
        if not client:
            return

        for contact_jid in await self._contacts(jid, ("to", "both")):
            if not is_local(contact_jid.domain):
                # RFC 6121 §4.3.1: the remote server answers with the presence of
                # each available resource of the contact.
                await route_remote(
                    ET.Element(
                        "presence",
                        attrib={
                            "from": jid.bare(),
                            "to": contact_jid.bare(),
                            "type": PresenceType.PROBE.value,
                        },
                    )
                )
                continue
            available = await self._available_resources(contact_jid)
            for resource, presence in available.items():
                sender = JID(
                    user=contact_jid.user, domain=contact_jid.domain, resource=resource
                )
                client.transport.write(self._presence_stanza(sender, jid, presence))

        pending_items = await self._get_pending_list(jid)
        if pending_items:
            for raw_item in pending_items:
                client.transport.write(
                    raw_item.encode() if isinstance(raw_item, str) else raw_item
                )
            await self._delete_pending_presence(jid)

    @staticmethod
    def _presence_stanza(
        sender: JID, to: JID, presence: Union[ResourcePresence, None]
    ) -> bytes:
        """<presence/> from ``sender`` to ``to``; None or unavailable -> unavailable."""
        attrib = {"from": str(sender), "to": str(to)}
        available = (
            presence is not None
            and presence.get("presence_type") == PresenceType.AVAILABLE
        )
        if not available:
            attrib["type"] = PresenceType.UNAVAILABLE.value
        element = ET.Element("presence", attrib=attrib)
        if presence is not None:
            if available and presence.get("show"):
                ET.SubElement(element, "show").text = str(presence["show"])
            if presence.get("status"):
                ET.SubElement(element, "status").text = str(presence["status"])
            if available and presence.get("priority") is not None:
                ET.SubElement(element, "priority").text = str(presence["priority"])
        return ET.tostring(element)

    async def _contacts(self, jid: JID, subscriptions: Tuple[str, ...]) -> List[JID]:
        """
        Contacts (local and remote) in the roster of ``jid`` with one of
        ``subscriptions``.
        """
        contacts = []
        for raw_item in await self._roster.roster_by_jid(JID(jid.bare())):
            item = ET.fromstring(raw_item)
            if item.attrib.get("subscription") not in subscriptions:
                continue
            try:
                contacts.append(JID(item.attrib["jid"]))
            except ValueError:
                continue  # roster item of a server or a service (no user)
        return contacts

    async def _available_resources(self, jid: JID) -> dict:
        async with self._lock:
            resources = dict(self._online_status.get(jid.bare(), {}))
        return {
            resource: presence
            for resource, presence in resources.items()
            if presence.get("presence_type") == PresenceType.AVAILABLE
        }

    async def _broadcast_presence(
        self, jid: JID, presence: Union[ResourcePresence, None]
    ) -> None:
        """
        Sends the presence of the resource ``jid`` (None: unavailable) to the online
        resources of every contact subscribed to it (subscription "from" or "both").
        """
        for contact_jid in await self._contacts(jid, ("from", "both")):
            if not is_local(contact_jid.domain):
                # RFC 6121 §4.2.2/§4.5.2: to the bare JID, the remote server
                # delivers it to the available resources of the contact.
                await route_remote(
                    self._presence_stanza(jid, JID(contact_jid.bare()), presence)
                )
                continue
            for client in await self._connections.get_transport_online(
                JID(contact_jid.bare())
            ):
                client.transport.write(self._presence_stanza(jid, client.jid, presence))
