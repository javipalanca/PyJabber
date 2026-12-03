import xml.etree.ElementTree as ET
from typing import TYPE_CHECKING, Union
from uuid import uuid4

import loguru

from pyjabber.features.presence.Enums import PresenceType
from pyjabber.stream.JID import JID
from pyjabber.stream.server.routing import route_remote
from pyjabber.utils import ClarkNotation as CN

if TYPE_CHECKING:
    from pyjabber.features.presence.PresenceFeature import Presence

    BaseClass = Presence
else:
    BaseClass = object


class PresenceRemoteMixin(BaseClass):
    """
    Presences received from remote servers (S2S), addressed to local users.

    The stream negotiation and the stanza handler already checked that 'from'
    belongs to the remote server and 'to' to this one.
    """

    async def feed_remote(self, element: ET.Element):
        try:
            sender = JID(element.attrib["from"])
            receiver = JID(element.attrib["to"])
        except ValueError:
            return  # from or to a server: nothing to do with it

        handlers = {
            None: self._remote_deliver,
            PresenceType.UNAVAILABLE.value: self._remote_deliver,
            "error": self._remote_deliver,
            PresenceType.PROBE.value: self._remote_probe,
            "subscribe": self._remote_subscribe,
            "subscribed": self._remote_subscribed,
            "unsubscribe": self._remote_unsubscribe,
            "unsubscribed": self._remote_unsubscribed,
        }
        handler = handlers.get(element.attrib.get("type"))
        if handler is None:
            loguru.logger.warning(f"Presence with unknown type from <{sender}>")
            return

        # Local clients speak the jabber:client namespace.
        CN.update_namespace("jabber:client", element)
        try:
            await handler(sender, receiver, element)
        except Exception:
            loguru.logger.exception(f"Presence: error handling a presence of {sender}")

    async def _write_online(self, receiver: JID, payload: bytes) -> bool:
        """
        Delivers ``payload`` to the resource ``receiver`` (full JID) or to all the
        available resources of the account (bare JID). Returns False if none of
        them is online.
        """
        clients = await self._connections.get_transport_online(receiver)
        for client in clients:
            client.transport.write(payload)
        return bool(clients)

    async def _remote_deliver(self, sender: JID, receiver: JID, element: ET.Element):
        """Available, unavailable and error presences (RFC 6121 §4.2.3, §4.5.3)."""
        await self._write_online(receiver, ET.tostring(element))

    async def _remote_probe(self, sender: JID, receiver: JID, _: ET.Element):
        """
        RFC 6121 §4.3.2: answer with the presence of each available resource of the
        local user, if the remote one is subscribed to it.
        """
        prober = JID(sender.bare())
        contact = await self._roster.search_contact(JID(receiver.bare()), prober.bare())
        if contact is None or contact[1].attrib.get("subscription") not in (
            "from",
            "both",
        ):
            await route_remote(
                self._subscription_stanza(
                    receiver.bare(), prober.bare(), "unsubscribed"
                )
            )
            return

        available = await self._available_resources(receiver)
        if not available:
            await route_remote(
                self._presence_stanza(JID(receiver.bare()), prober, None)
            )
            return
        for resource, presence in available.items():
            sender_jid = JID(
                user=receiver.user, domain=receiver.domain, resource=resource
            )
            await route_remote(self._presence_stanza(sender_jid, prober, presence))

    async def _remote_subscribe(self, sender: JID, receiver: JID, element: ET.Element):
        """
        A remote user asks for the presence of a local one (RFC 6121 §3.1.3): it is
        approved at once if it was already, otherwise the request is delivered to
        the local user (kept for later if it is offline).
        """
        contact = await self._roster.search_contact(JID(receiver.bare()), sender.bare())
        if contact is not None and contact[1].attrib.get("subscription") in (
            "from",
            "both",
        ):
            await route_remote(
                self._subscription_stanza(
                    receiver.bare(), sender.bare(), "subscribed", element
                )
            )
            return

        request = self._subscription_stanza(
            sender.bare(), receiver.bare(), "subscribe", element
        )
        if not await self._write_online(JID(receiver.bare()), request):
            await self._store_pending_presence(JID(receiver.bare()), request)

    async def _remote_subscribed(self, sender: JID, receiver: JID, element: ET.Element):
        """
        A remote contact approved the subscription request of a local user
        (RFC 6121 §3.1.6). Ignored if there is no request pending.
        """
        new_item = await self._update_pending_item(
            receiver, sender.bare(), {"none": "to", "from": "both"}, needs_ask=True
        )
        if new_item is not None:
            await self._write_online(
                JID(receiver.bare()),
                self._subscription_stanza(
                    sender.bare(), receiver.bare(), "subscribed", element
                ),
            )

    async def _remote_unsubscribe(
        self, sender: JID, receiver: JID, element: ET.Element
    ):
        """A remote user is no longer subscribed to a local one (RFC 6121 §3.3.3)."""
        new_item = await self._update_pending_item(
            receiver, sender.bare(), {"from": "none", "both": "to"}
        )
        if new_item is not None:
            await self._write_online(
                JID(receiver.bare()),
                self._subscription_stanza(
                    sender.bare(), receiver.bare(), "unsubscribe", element
                ),
            )
            # The remote user no longer receives the presence of the local one
            for resource in await self._available_resources(receiver):
                await route_remote(
                    self._presence_stanza(
                        JID(
                            user=receiver.user,
                            domain=receiver.domain,
                            resource=resource,
                        ),
                        JID(sender.bare()),
                        None,
                    )
                )

    async def _remote_unsubscribed(
        self, sender: JID, receiver: JID, element: ET.Element
    ):
        """
        A remote contact cancelled (or denied) the subscription of a local user
        (RFC 6121 §3.2.3).
        """
        new_item = await self._update_pending_item(
            receiver,
            sender.bare(),
            {"to": "none", "both": "from"},
            drop_ask=True,
        )
        if new_item is not None:
            await self._write_online(
                JID(receiver.bare()),
                self._subscription_stanza(
                    sender.bare(), receiver.bare(), "unsubscribed", element
                ),
            )

    async def _update_pending_item(
        self,
        owner: JID,
        contact: str,
        transitions: dict,
        needs_ask: bool = False,
        drop_ask: bool = False,
    ) -> Union[ET.Element, None]:
        """
        Changes the subscription of an existing item of the roster of ``owner``
        and pushes it to its resources. Returns None (nothing changed) if there is
        no such item, if ``needs_ask`` and there was no request pending, or if
        neither the subscription nor the 'ask' changed.
        """
        found = await self._roster.search_contact(JID(owner.bare()), contact)
        if found is None:
            return None
        contact_id, item = found

        if needs_ask and "ask" not in item.attrib:
            return None

        new_item = item.__copy__()
        changed = False
        subscription = item.attrib.get("subscription", "none")
        if subscription in transitions:
            new_item.attrib["subscription"] = transitions[subscription]
            changed = True
        if (needs_ask or drop_ask) and "ask" in new_item.attrib:
            new_item.attrib.pop("ask")
            changed = True
        if not changed:
            return None

        await self._roster.update_contact(JID(owner.bare()), contact_id, new_item)
        await self._roster._roster_push(JID(owner.bare()), new_item)
        return new_item

    @staticmethod
    def _subscription_stanza(
        from_: str, to: str, type_: str, request: ET.Element = None
    ) -> bytes:
        attrib = {"from": from_, "to": to, "type": type_}
        attrib["id"] = (
            request.attrib.get("id") if request is not None else None
        ) or str(uuid4())
        return ET.tostring(ET.Element("presence", attrib=attrib))
