import asyncio
from typing import Union
from uuid import uuid4
from xml.etree import ElementTree as ET

import loguru

from pyjabber import AppConfig
from pyjabber.network.ConnectionManager import ConnectionManager
from pyjabber.plugins.xep_0060.error import ErrorType, error_response
from pyjabber.plugins.xep_0060.PubSubMixin import (
    PUBSUB_NS,
    PUBSUB_OWNER_NS,
    PubSubMixin,
)
from pyjabber.plugins.xep_0060.types import (
    Affiliation,
    Node,
    NodeItem,
    Subscriber,
    Subscription,
)
from pyjabber.plugins.xep_0060.utils import success_response
from pyjabber.stanzas.Message import Message
from pyjabber.stream.JID import JID

ET.register_namespace("", "http://jabber.org/protocol/pubsub#event")


class PubSub(PubSubMixin):
    _nodes: list[Node] = []
    _subscribers: list[Subscriber] = []
    _node_items: dict[str, list[NodeItem]] = {}  # Key: Node id

    _pubsub_metadata = {}

    _pubsub_item = None
    _pubsub_jid = None
    _pubsub_category = None
    _pubsub_var = None

    _operations = {
        "subscribe": "subscribe",
        "unsubscribe": "unsubscribe",
        "subscriptions": "retrieve_subscriptions",
        "items": "retrieve_items_node",
        "publish": "publish",
        "retract": "retract",
        "create": "create_node",
        "configure": "configure_node",
        "delete": "delete_node",
        "purge": "purge",
        "default": "get_default_node_config",
    }

    _lock = asyncio.Lock()

    __slots__ = "_connections"

    def __init__(self):
        self._connections = ConnectionManager()

    async def start(self):
        """
        Initialize the PubSub plugin.
        MUST BE CALLED right after its instantiation.
        """
        await self._update_memory_from_database()

        self._pubsub_metadata["item"] = next(
            (
                (key, item)
                for key, item in AppConfig.app_config.items.items()
                if "pubsub" in key
            ),
            None,
        )

        self._pubsub_metadata["jid"] = self._pubsub_metadata["item"][0].replace(
            "$", AppConfig.app_config.host
        )
        self._pubsub_metadata["category"] = self._pubsub_metadata["item"][1]["category"]
        self._pubsub_metadata["var"] = self._pubsub_metadata["item"][1]["var"]

    async def feed(self, jid: JID, element: ET.Element):
        try:
            operation_function = self._retrieve_operation(jid, element)
            return await operation_function(element, jid)
        except Exception:
            # Answer the request: the client would otherwise wait until its timeout.
            loguru.logger.exception(f"PUBSUB: error handling a request from {jid}")
            return error_response(element, jid, ErrorType.INTERNAL_SERVER_ERROR)

    def _node(self, node: str) -> Union[Node, None]:
        return next((n for n in self._nodes if n["node"] == node), None)

    def _subscription(self, node: str, jid: JID) -> Union[Subscriber, None]:
        return next(
            (
                s
                for s in self._subscribers
                if s["node"] == node and s["jid"] == jid.bare()
            ),
            None,
        )

    def _can_publish(self, node: Node, jid: JID) -> bool:
        if node["owner"] == jid.bare():
            return True
        sub = self._subscription(node["node"], jid)
        return sub is not None and sub["affiliation"] in (
            Affiliation.OWNER,
            Affiliation.PUBLISHER,
        )

    async def create_node(self, element: ET.Element, jid: JID):
        """
        Creates a new node in the pubsub service.
        The owner will be the creator of the node.
        """
        pubsub = element.find(f"{{{PUBSUB_NS}}}pubsub")
        create = pubsub.find(f"{{{PUBSUB_NS}}}create")

        new_node = create.attrib.get("node")
        if not new_node:
            return error_response(element, jid, ErrorType.NOT_ACCEPTABLE)

        match_node = self._node(new_node)
        if match_node:
            if match_node["owner"] == jid.bare():
                iq_res, pubsub = success_response(element)
                ET.SubElement(
                    pubsub, f"{{{PUBSUB_NS}}}create", attrib={"node": new_node}
                )
                return ET.tostring(iq_res)
            return error_response(element, jid, ErrorType.CONFLICT)

        # TODO: create the node with the configuration form of <configure/>, if any.
        item: Node = {
            "node": new_node,
            "owner": jid.bare(),
            "name": None,
            "type": "leaf",
            "max_items": 1024,
        }

        insert_item = await self._insert_pubsub_node_database(item)
        await self._insert_pubsub_node_memory(insert_item or item)

        iq_res, pubsub = success_response(element)
        ET.SubElement(pubsub, f"{{{PUBSUB_NS}}}create", attrib={"node": new_node})
        return ET.tostring(iq_res)

    async def delete_node(self, element: ET.Element, jid: JID):
        """
        Deletes a node, its items and its subscriptions. ONLY the owner can delete it.
        """
        pubsub = element.find(f"{{{PUBSUB_OWNER_NS}}}pubsub")
        delete = pubsub.find(f"{{{PUBSUB_OWNER_NS}}}delete")
        delete_node = delete.attrib.get("node")

        if not delete_node:
            return error_response(element, jid, ErrorType.NODEID_REQUIRED)

        match_node = self._node(delete_node)
        if not match_node:
            return error_response(element, jid, ErrorType.ITEM_NOT_FOUND)

        if match_node["owner"] != jid.bare():
            return error_response(element, jid, ErrorType.FORBIDDEN)

        await self._delete_pubsub_node_database(delete_node)
        await self._delete_pubsub_node_memory(delete_node)

        iq_res, pubsub_res = success_response(element)
        iq_res.remove(pubsub_res)
        return ET.tostring(iq_res)

    async def retrieve_items_node(self, element: ET.Element, jid: JID):
        """
        Retrieve all items of a node. Allowed for the owner, publishers and subscribers.
        """
        pubsub = element.find(f"{{{PUBSUB_NS}}}pubsub")
        items = pubsub.find(f"{{{PUBSUB_NS}}}items")
        node = items.attrib.get("node")

        if node is None:
            return error_response(element, jid, ErrorType.NODEID_REQUIRED)

        match_node = self._node(node)
        if not match_node:
            return error_response(element, jid, ErrorType.ITEM_NOT_FOUND)

        if not self._can_publish(match_node, jid):
            sub = self._subscription(node, jid)
            if sub is None or sub["subscription"] != Subscription.SUBSCRIBED.value:
                return error_response(element, jid, ErrorType.FORBIDDEN)

        async with self._lock:
            items_list = list(self._node_items.get(node, []))

        iq_res, pubsub_res = success_response(element)
        items_res = ET.SubElement(
            pubsub_res, f"{{{PUBSUB_NS}}}items", attrib={"node": node}
        )
        for i in items_list:
            item = ET.SubElement(
                items_res, f"{{{PUBSUB_NS}}}item", attrib={"id": i["item_id"]}
            )
            item.append(ET.fromstring(i["payload"]))

        return ET.tostring(iq_res)

    async def subscribe(self, element: ET.Element, jid: JID):
        """
        Subscribe to a node. New subscribers get the MEMBER affiliation.
        """
        pubsub = element.find(f"{{{PUBSUB_NS}}}pubsub")
        subscribe = pubsub.find(f"{{{PUBSUB_NS}}}subscribe")
        node = subscribe.attrib.get("node")
        jid_request = subscribe.attrib.get("jid")

        if node is None:
            return error_response(element, jid, ErrorType.NODEID_REQUIRED)

        if jid_request is None:
            return error_response(element, jid, ErrorType.INVALID_JID)

        jid_request = JID(jid_request)
        if jid_request.bare() != jid.bare():
            return error_response(element, jid, ErrorType.INVALID_JID)

        if self._node(node) is None:
            return error_response(element, jid, ErrorType.ITEM_NOT_FOUND)

        current = self._subscription(node, jid_request)
        if current is not None:
            if current["subscription"] == Subscription.PENDING.value:
                return error_response(element, jid, ErrorType.PENDING_SUBSCRIPTION)
            subid = current["subid"]
        else:
            new_item: Subscriber = {
                "node": node,
                "jid": jid_request.bare(),
                "subid": str(uuid4()),
                "subscription": Subscription.SUBSCRIBED.value,
                "affiliation": Affiliation.MEMBER,
            }
            stored = await self._insert_pubsub_sub_database(new_item)
            await self._insert_pubsub_sub_memory(stored or new_item)
            subid = new_item["subid"]

        iq_res, pubsub = success_response(element)
        ET.SubElement(
            pubsub,
            f"{{{PUBSUB_NS}}}subscription",
            attrib={
                "node": node,
                "jid": jid_request.bare(),
                "subid": subid,
                "subscription": Subscription.SUBSCRIBED.value,
            },
        )
        return ET.tostring(iq_res)

    async def unsubscribe(self, element: ET.Element, jid: JID):
        """
        Unsubscribe from a node
        """
        pubsub = element.find(f"{{{PUBSUB_NS}}}pubsub")
        unsubscribe = pubsub.find(f"{{{PUBSUB_NS}}}unsubscribe")
        node = unsubscribe.attrib.get("node")
        jid_request = unsubscribe.attrib.get("jid")
        subid = unsubscribe.attrib.get("subid")

        if node is None:
            return error_response(element, jid, ErrorType.NODEID_REQUIRED)

        if jid_request is None:
            return error_response(element, jid, ErrorType.INVALID_JID)

        jid_request = JID(jid_request)
        if jid_request.bare() != jid.bare():
            return error_response(element, jid, ErrorType.INVALID_JID)

        if self._node(node) is None:
            return error_response(element, jid, ErrorType.ITEM_NOT_FOUND)

        current = self._subscription(node, jid_request)
        if current is None:
            return error_response(element, jid, ErrorType.NOT_SUBSCRIBED)
        if subid is not None and subid != current["subid"]:
            return error_response(element, jid, ErrorType.INVALID_SUBID)

        sub_item = await self._delete_pubsub_sub_memory(node, jid_request)
        if sub_item:
            await self._delete_pubsub_sub_database(sub_item)

        iq_res, pubsub_res = success_response(element)
        iq_res.remove(pubsub_res)
        return ET.tostring(iq_res)

    async def retrieve_subscriptions(self, element: ET.Element, jid: JID):
        """
        <pubsub><subscriptions/></pubsub>: the requester's own subscriptions (optionally
        for one node). <pubsub#owner><subscriptions node/></pubsub#owner>: all the
        subscriptions of a node, only for its owner.
        """
        owner_query = element.find(f"{{{PUBSUB_OWNER_NS}}}pubsub")
        if owner_query is not None:
            subscriptions = owner_query.find(f"{{{PUBSUB_OWNER_NS}}}subscriptions")
            node = subscriptions.attrib.get("node")
            if node is None:
                return error_response(element, jid, ErrorType.NODEID_REQUIRED)
            match_node = self._node(node)
            if match_node is None:
                return error_response(element, jid, ErrorType.ITEM_NOT_FOUND)
            if match_node["owner"] != jid.bare():
                return error_response(element, jid, ErrorType.FORBIDDEN)
            selected = [s for s in self._subscribers if s["node"] == node]
            ns = PUBSUB_OWNER_NS
        else:
            subscriptions = element.find(f"{{{PUBSUB_NS}}}pubsub").find(
                f"{{{PUBSUB_NS}}}subscriptions"
            )
            node = subscriptions.attrib.get("node")
            selected = [
                s
                for s in self._subscribers
                if s["jid"] == jid.bare() and (node is None or s["node"] == node)
            ]
            ns = PUBSUB_NS

        iq_res, pubsub = success_response(element, owner=ns == PUBSUB_OWNER_NS)
        attrib = {"node": node} if node and ns == PUBSUB_OWNER_NS else {}
        subscriptions_res = ET.SubElement(pubsub, f"{{{ns}}}subscriptions", attrib)
        for sub in selected:
            attrib = {
                "jid": sub["jid"],
                "subscription": sub["subscription"],
                "subid": sub["subid"],
            }
            if ns == PUBSUB_NS:
                attrib["node"] = sub["node"]
            ET.SubElement(subscriptions_res, f"{{{ns}}}subscription", attrib=attrib)

        return ET.tostring(iq_res)

    def retrieve_affiliations(self, element: ET.Element, jid: str):  # pragma: no cover
        pass

    async def purge(self, element: ET.Element, jid: JID):
        """Deletes all the items of a node. ONLY the owner can purge it."""
        pubsub = element.find(f"{{{PUBSUB_OWNER_NS}}}pubsub")
        purge = pubsub.find(f"{{{PUBSUB_OWNER_NS}}}purge")
        node = purge.attrib.get("node")

        if node is None:
            return error_response(element, jid, ErrorType.NODEID_REQUIRED)

        target_node = self._node(node)
        if target_node is None:
            return error_response(element, jid, ErrorType.ITEM_NOT_FOUND)

        if target_node["owner"] != jid.bare():
            return error_response(element, jid, ErrorType.FORBIDDEN)

        await self._purge_pubsub_items_database(node)
        await self._purge_pubsub_items_memory(node)

        iq_res, pubsub_res = success_response(element, True)
        iq_res.remove(pubsub_res)
        return ET.tostring(iq_res)

    async def retract(self, element: ET.Element, jid: JID):
        """Deletes an item from a node and notifies the subscribers."""
        pubsub = element.find(f"{{{PUBSUB_NS}}}pubsub")
        retract = pubsub.find(f"{{{PUBSUB_NS}}}retract")
        node = retract.attrib.get("node")
        item = retract.find(f"{{{PUBSUB_NS}}}item")
        item_id = item.attrib.get("id") if item is not None else None

        if node is None:
            return error_response(element, jid, ErrorType.NODEID_REQUIRED)

        if item_id is None:
            return error_response(element, jid, ErrorType.ITEM_REQUIRED)

        target_node = self._node(node)
        if target_node is None:
            return error_response(element, jid, ErrorType.ITEM_NOT_FOUND)

        if not self._can_publish(target_node, jid):
            return error_response(element, jid, ErrorType.FORBIDDEN)

        removed = await self._delete_pubsub_item_memory(node, item_id)
        if removed is None:
            return error_response(element, jid, ErrorType.ITEM_NOT_FOUND)
        await self._delete_pubsub_item_database(removed)

        await self.send_notification(removed, retract=True)

        iq_res, pubsub_res = success_response(element)
        iq_res.remove(pubsub_res)
        return ET.tostring(iq_res)

    async def publish(self, element: ET.Element, jid: JID):
        pubsub = element.find(f"{{{PUBSUB_NS}}}pubsub")
        publish = pubsub.find(f"{{{PUBSUB_NS}}}publish")
        item = publish.find(f"{{{PUBSUB_NS}}}item")

        node = publish.attrib.get("node", None)
        if node is None:
            return error_response(element, jid, ErrorType.NODEID_REQUIRED)

        if item is None:
            return error_response(element, jid, ErrorType.ITEM_REQUIRED)
        if len(item) == 0:
            # A child element without children is still a payload: never rely on
            # the truth value of an Element (it is False when it has no children).
            return error_response(element, jid, ErrorType.PAYLOAD_REQUIRED)
        payload = item[0]
        item_id = item.attrib.get("id") or str(uuid4())

        target_node = self._node(node)
        if target_node is None:
            return error_response(element, jid, ErrorType.ITEM_NOT_FOUND)

        if not self._can_publish(target_node, jid):
            return error_response(element, jid, ErrorType.FORBIDDEN)

        new_item: NodeItem = {
            "node": node,
            "publisher": jid.bare(),
            "item_id": item_id,
            "payload": ET.tostring(payload, encoding="unicode"),
        }

        if await self._update_pubsub_item_memory(new_item):
            await self._update_pubsub_item_database(new_item)
        else:
            await self._insert_pubsub_item_memory(new_item)
            await self._insert_pubsub_item_database(new_item)

        await self.send_notification(new_item)

        iq_res, pubsub = success_response(element)
        publish = ET.SubElement(
            pubsub, f"{{{PUBSUB_NS}}}publish", attrib={"node": node}
        )
        ET.SubElement(publish, f"{{{PUBSUB_NS}}}item", attrib={"id": item_id})
        return ET.tostring(iq_res)

    async def send_notification(self, item: NodeItem, retract: bool = False):
        """Sends the item (or its retraction) to the online subscribers of the node."""
        async with self._lock:
            receivers = [
                receiver["jid"]
                for receiver in self._subscribers
                if receiver["node"] == item["node"]
                and receiver["subscription"] == Subscription.SUBSCRIBED.value
            ]

        event = ET.Element(
            "event", attrib={"xmlns": "http://jabber.org/protocol/pubsub#event"}
        )
        items = ET.SubElement(event, "items", attrib={"node": item["node"]})

        if retract:
            ET.SubElement(items, "retract", attrib={"id": item["item_id"]})
        else:
            item_notification = ET.SubElement(
                items, "item", attrib={"id": item["item_id"]}
            )
            if item["payload"] is not None:
                item_notification.append(ET.fromstring(item["payload"]))

        for receiver in receivers:
            for client in await self._connections.get_transport_online(JID(receiver)):
                message = Message(
                    mto=str(client.jid),
                    mfrom=self._pubsub_metadata["jid"],
                    id=str(uuid4()),
                    mtype=None,
                    body=event,
                )
                client.transport.write(ET.tostring(message))
