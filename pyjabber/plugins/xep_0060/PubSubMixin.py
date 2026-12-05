from typing import TYPE_CHECKING, Callable, List, Union
from xml.etree import ElementTree as ET

from sqlalchemy import and_, delete, insert, select, update

from pyjabber.db.database import DB
from pyjabber.db.model import Model
from pyjabber.plugins.xep_0060.error import ErrorType, error_response
from pyjabber.plugins.xep_0060.types import Node, NodeItem, Subscriber
from pyjabber.stream.JID import JID
from pyjabber.utils import ClarkNotation as CN

if TYPE_CHECKING:
    from pyjabber.plugins.xep_0060.xep_0060 import PubSub

    BaseClass = PubSub
else:
    BaseClass = object

PUBSUB_NS = "http://jabber.org/protocol/pubsub"
PUBSUB_OWNER_NS = "http://jabber.org/protocol/pubsub#owner"


class PubSubMixin(BaseClass):
    """
    Storage of the PubSub service.

    The state lives in memory (``_nodes``, ``_subscribers`` and ``_node_items``, the
    source of truth while the server runs) and is persisted in the database. The
    ``*_memory`` methods must be called with ``self._lock`` NOT held; they take it.
    """

    async def _update_memory_from_database(self):
        """
        Load nodes, subscriptions and items from the database into memory.
        Intended to be used ONLY ONCE, when the server starts.
        """
        async with await DB.connection_async() as con:
            nodes = (await con.execute(select(Model.Pubsub))).all()
            subscribers = (await con.execute(select(Model.PubsubSubscribers))).all()
            items = (await con.execute(select(Model.PubsubItems))).all()

        async with self._lock:
            self._nodes.clear()
            self._nodes.extend(Node(**row._asdict()) for row in nodes)

            self._subscribers.clear()
            self._subscribers.extend(Subscriber(**row._asdict()) for row in subscribers)

            self._node_items.clear()
            for node in self._nodes:
                self._node_items[node["node"]] = []
            for row in items:
                self._node_items.setdefault(row.node, []).append(
                    NodeItem(**row._asdict())
                )

    ###################################
    ############### NODE ##############
    ###################################

    async def _insert_pubsub_node_memory(self, item: Node) -> Union[Node, None]:
        """
        Inserts a new node in memory (with an empty list of items).
        If the node already exists, it is not overwritten and None is returned.
        """
        async with self._lock:
            if any(n["node"] == item["node"] for n in self._nodes):
                return None
            self._nodes.append(item)
            self._node_items.setdefault(item["node"], [])
            return item

    async def _update_pubsub_node_memory(self, item: Node) -> Union[Node, None]:
        async with self._lock:
            for i, n in enumerate(self._nodes):
                if n["node"] == item["node"]:
                    self._nodes[i] = item
                    return item
            return None

    async def _delete_pubsub_node_memory(self, node: str) -> Union[Node, None]:
        """Deletes a node, its items and its subscriptions from memory."""
        async with self._lock:
            for i, n in enumerate(self._nodes):
                if n["node"] == node:
                    self._nodes.pop(i)
                    self._node_items.pop(node, None)
                    self._subscribers[:] = [
                        s for s in self._subscribers if s["node"] != node
                    ]
                    return n
            return None

    @staticmethod
    async def _insert_pubsub_node_database(item: Node) -> Union[Node, None]:
        async with await DB.connection_async() as con:
            query = (
                insert(Model.Pubsub)
                .values(
                    node=item["node"],
                    owner=item["owner"],
                    name=item["name"],
                    type=item["type"],
                    max_items=item["max_items"],
                )
                .returning(Model.Pubsub)
            )
            row = (await con.execute(query)).first()
            await con.commit()
            return Node(**row._asdict()) if row is not None else None

    @staticmethod
    async def _update_pubsub_node_database(item: Node) -> Union[Node, None]:
        async with await DB.connection_async() as con:
            query = (
                update(Model.Pubsub)
                .where(Model.Pubsub.c.node == item["node"])
                .values(
                    owner=item["owner"],
                    name=item["name"],
                    type=item["type"],
                    max_items=item["max_items"],
                )
                .returning(Model.Pubsub)
            )
            row = (await con.execute(query)).first()
            await con.commit()
            return Node(**row._asdict()) if row is not None else None

    @staticmethod
    async def _delete_pubsub_node_database(node: str) -> Union[Node, None]:
        """Deletes a node, its items and its subscriptions from the database."""
        async with await DB.connection_async() as con:
            await con.execute(
                delete(Model.PubsubItems).where(Model.PubsubItems.c.node == node)
            )
            await con.execute(
                delete(Model.PubsubSubscribers).where(
                    Model.PubsubSubscribers.c.node == node
                )
            )
            query = (
                delete(Model.Pubsub)
                .where(Model.Pubsub.c.node == node)
                .returning(Model.Pubsub)
            )
            row = (await con.execute(query)).first()
            await con.commit()
            return Node(**row._asdict()) if row is not None else None

    ###################################
    ############### SUBS ##############
    ###################################

    async def _insert_pubsub_sub_memory(
        self, item: Subscriber
    ) -> Union[Subscriber, None]:
        """
        Inserts a subscription in memory. A JID has at most one subscription per node:
        if it already exists, nothing is inserted and None is returned.
        """
        async with self._lock:
            if any(
                s["node"] == item["node"] and s["jid"] == item["jid"]
                for s in self._subscribers
            ):
                return None
            self._subscribers.append(item)
            return item

    async def _update_pubsub_sub_memory(
        self, item: Subscriber
    ) -> Union[Subscriber, None]:
        async with self._lock:
            for i, s in enumerate(self._subscribers):
                if s["node"] == item["node"] and s["jid"] == item["jid"]:
                    self._subscribers[i] = item
                    return item
            return None

    async def _delete_pubsub_sub_memory(
        self, node: str, jid: JID, subid: Union[str, None] = None
    ) -> Union[Subscriber, None]:
        """Deletes the subscription of ``jid`` to ``node`` (and ``subid`` if given)."""
        async with self._lock:
            for i, s in enumerate(self._subscribers):
                if (
                    s["node"] == node
                    and s["jid"] == jid.bare()
                    and (subid is None or s["subid"] == subid)
                ):
                    return self._subscribers.pop(i)
            return None

    @staticmethod
    async def _insert_pubsub_sub_database(
        subscriber: Subscriber,
    ) -> Union[Subscriber, None]:
        async with await DB.connection_async() as con:
            query = (
                insert(Model.PubsubSubscribers)
                .values(
                    node=subscriber["node"],
                    jid=subscriber["jid"],
                    subid=subscriber["subid"],
                    subscription=subscriber["subscription"],
                    affiliation=subscriber["affiliation"],
                )
                .returning(Model.PubsubSubscribers)
            )
            row = (await con.execute(query)).first()
            await con.commit()
            return Subscriber(**row._asdict()) if row is not None else None

    @staticmethod
    async def _update_pubsub_sub_database(item: Subscriber) -> Union[Subscriber, None]:
        async with await DB.connection_async() as con:
            query = (
                update(Model.PubsubSubscribers)
                .where(
                    and_(
                        Model.PubsubSubscribers.c.node == item["node"],
                        Model.PubsubSubscribers.c.jid == item["jid"],
                        Model.PubsubSubscribers.c.subid == item["subid"],
                    )
                )
                .values(
                    subscription=item["subscription"],
                    affiliation=item["affiliation"],
                )
                .returning(Model.PubsubSubscribers)
            )
            row = (await con.execute(query)).first()
            await con.commit()
            return Subscriber(**row._asdict()) if row is not None else None

    @staticmethod
    async def _delete_pubsub_sub_database(item: Subscriber) -> Union[Subscriber, None]:
        async with await DB.connection_async() as con:
            query = (
                delete(Model.PubsubSubscribers)
                .where(
                    and_(
                        Model.PubsubSubscribers.c.node == item["node"],
                        Model.PubsubSubscribers.c.jid == JID(item["jid"]).bare(),
                        Model.PubsubSubscribers.c.subid == item["subid"],
                    )
                )
                .returning(Model.PubsubSubscribers)
            )
            row = (await con.execute(query)).first()
            await con.commit()
            return Subscriber(**row._asdict()) if row is not None else None

    ###################################
    ############### ITEM ##############
    ###################################

    async def _insert_pubsub_item_memory(self, item: NodeItem) -> NodeItem:
        async with self._lock:
            self._node_items.setdefault(item["node"], []).append(item)
            return item

    async def _update_pubsub_item_memory(self, item: NodeItem) -> Union[NodeItem, None]:
        async with self._lock:
            items = self._node_items.get(item["node"], [])
            for i, current in enumerate(items):
                if current["item_id"] == item["item_id"]:
                    items[i] = item
                    return item
            return None

    async def _delete_pubsub_item_memory(
        self, node: str, itemid: str
    ) -> Union[NodeItem, None]:
        async with self._lock:
            items = self._node_items.get(node, [])
            for i, current in enumerate(items):
                if current["item_id"] == itemid:
                    return items.pop(i)
            return None

    async def _purge_pubsub_items_memory(self, node: str) -> None:
        async with self._lock:
            if node in self._node_items:
                self._node_items[node] = []

    @staticmethod
    async def _insert_pubsub_item_database(item: NodeItem) -> Union[NodeItem, None]:
        async with await DB.connection_async() as con:
            query = (
                insert(Model.PubsubItems)
                .values(
                    node=item["node"],
                    publisher=item["publisher"],
                    item_id=item["item_id"],
                    payload=item["payload"],
                )
                .returning(Model.PubsubItems)
            )
            row = (await con.execute(query)).first()
            await con.commit()
            return NodeItem(**row._asdict()) if row is not None else None

    @staticmethod
    async def _update_pubsub_item_database(item: NodeItem) -> Union[NodeItem, None]:
        async with await DB.connection_async() as con:
            query = (
                update(Model.PubsubItems)
                .where(
                    and_(
                        Model.PubsubItems.c.node == item["node"],
                        Model.PubsubItems.c.item_id == item["item_id"],
                    )
                )
                .values(publisher=item["publisher"], payload=item["payload"])
                .returning(Model.PubsubItems)
            )
            row = (await con.execute(query)).first()
            await con.commit()
            return NodeItem(**row._asdict()) if row is not None else None

    @staticmethod
    async def _delete_pubsub_item_database(item: NodeItem) -> Union[NodeItem, None]:
        async with await DB.connection_async() as con:
            query = (
                delete(Model.PubsubItems)
                .where(
                    and_(
                        Model.PubsubItems.c.node == item["node"],
                        Model.PubsubItems.c.item_id == item["item_id"],
                    )
                )
                .returning(Model.PubsubItems)
            )
            row = (await con.execute(query)).first()
            await con.commit()
            return NodeItem(**row._asdict()) if row is not None else None

    @staticmethod
    async def _purge_pubsub_items_database(node: str) -> None:
        async with await DB.connection_async() as con:
            await con.execute(
                delete(Model.PubsubItems).where(Model.PubsubItems.c.node == node)
            )
            await con.commit()

    ###################################
    ############ DISPATCH #############
    ###################################

    def _retrieve_operation(self, jid: JID, element: ET.Element) -> Callable:
        """
        Returns the coroutine function that handles the PubSub operation of the IQ.
        Malformed or unsupported requests get a function that answers with the error.
        """

        def answer(error: ErrorType):
            async def respond(element: ET.Element, jid: JID):
                return error_response(element, jid, error)

            return respond

        pubsub_element = element.find(f"{{{PUBSUB_NS}}}pubsub")
        if pubsub_element is None:
            pubsub_element = element.find(f"{{{PUBSUB_OWNER_NS}}}pubsub")
        if pubsub_element is None:
            return answer(ErrorType.BAD_REQUEST)

        operations: List[str] = [
            CN.break_down(child.tag)[1] for child in pubsub_element
        ]
        # <publish-options/> and <options/> may accompany the main operation, and
        # <configure/> may accompany <create/> (create and configure, XEP-0060 8.1.3).
        companions = {"publish-options", "options"}
        if "create" in operations:
            companions.add("configure")
        main = [op for op in operations if op not in companions]

        if len(main) > 1:
            return answer(ErrorType.MORE_THAT_ONE_OP)
        if not main:
            return answer(ErrorType.NOT_ACCEPTABLE)

        operation_key = self._operations.get(main[0])
        function = getattr(self, operation_key, None) if operation_key else None
        if function is None:
            return answer(ErrorType.FEATURE_NOT_IMPLEMENTED)
        return function

    async def discover_items(self) -> List[Node]:
        """
        Returns the available nodes at the level specified in the query
        """
        async with self._lock:
            return list(self._nodes)

    async def discover_info(self, node: str) -> Union[Node, None]:
        """
        Return the info for a given node
        """
        async with self._lock:
            return next((n for n in self._nodes if n["node"] == node), None)
