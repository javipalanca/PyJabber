from typing import Callable, Dict
from xml.etree import ElementTree as ET

import loguru

from pyjabber import AppConfig
from pyjabber.plugins.xep_0004.field import FieldRequest, FieldTypes
from pyjabber.plugins.xep_0004.xep_0004 import FormType, generate_form
from pyjabber.plugins.xep_0030.utils import iq_skeleton, server_info, server_items
from pyjabber.plugins.xep_0060.xep_0060 import PubSub
from pyjabber.stanzas.error import StanzaError as SE
from pyjabber.stream.JID import JID
from pyjabber.utils import Singleton


class Disco(metaclass=Singleton):
    __slots__ = (
        "_handlers",
        "_config_path",
        "_pubsub",
        "_pubsub_jid",
        "_0363_jid",
        "_0363_max_size",
    )

    def __init__(self):
        self._handlers: Dict[str, Callable[[JID, ET.Element], bytes]] = {
            "info": self.handle_info,
            "items": self.handle_items,
        }
        self._config_path: str = AppConfig.app_config.config_path

        if "http://jabber.org/protocol/pubsub" in AppConfig.app_config.plugins:
            self._pubsub_jid = next(
                (s for s in AppConfig.app_config.items if "pubsub" in s), None
            )
            self._pubsub_jid = self._pubsub_jid.replace("$", AppConfig.app_config.host)
            self._pubsub = PubSub()

        if "urn:xmpp:http:upload:0" in AppConfig.app_config.plugins:
            self._0363_jid = next(
                (s for s in AppConfig.app_config.items if "upload" in s), None
            )
            self._0363_max_size = AppConfig.app_config.items[self._0363_jid]["extra"][
                "max-size"
            ]
            self._0363_jid = self._0363_jid.replace("$", AppConfig.app_config.host)

    async def feed(self, jid: JID, element: ET.Element):
        if len(element) != 1:
            return SE.invalid_xml()

        try:
            if element.find("{http://jabber.org/protocol/disco#info}query") is not None:
                return await self._handlers["info"](jid, element)

            elif (
                element.find("{http://jabber.org/protocol/disco#items}query")
                is not None
            ):
                return await self._handlers["items"](jid, element)

            else:
                return SE.bad_request()
        except Exception as e:
            loguru.logger.error(e)

    async def handle_info(self, _, element: ET.Element):
        to = element.attrib.get("to")

        # Pubsub info
        if self._pubsub_jid and to == self._pubsub_jid:
            iq_res, query_res = iq_skeleton(element, "info")
            query = element.find("{http://jabber.org/protocol/disco#info}query")
            node = query.attrib.get("node")

            if node:
                info = await self._pubsub.discover_info(node)
                if info is None:
                    return SE.item_not_found()

                ET.SubElement(
                    query_res,
                    "{http://jabber.org/protocol/disco#info}identity",
                    attrib={"category": "pubsub", "type": info["type"] or "leaf"},
                )
                return ET.tostring(iq_res)

            ET.SubElement(
                query_res,
                "{http://jabber.org/protocol/disco#info}identity",
                attrib={"category": "pubsub", "type": "service"},
            )
            ET.SubElement(
                query_res,
                "{http://jabber.org/protocol/disco#info}feature",
                attrib={"var": "http://jabber.org/protocol/pubsub"},
            )

            return ET.tostring(iq_res)

        # XEP 0363 (HTTP File Upload) info
        elif self._0363_jid and to == self._0363_jid:
            iq_res, query_res = iq_skeleton(element, "info")
            ET.SubElement(
                query_res,
                "{http://jabber.org/protocol/disco#info}identity",
                attrib={
                    "category": "store",
                    "type": "file",
                    "name": "HTTP File Upload",
                },
            )
            ET.SubElement(
                query_res,
                "{http://jabber.org/protocol/disco#info}feature",
                attrib={"var": "urn:xmpp:http:upload:0"},
            )

            dataform = generate_form(
                form_type=FormType.RESULT,
                fields=[
                    FieldRequest(
                        var="FORM_TYPE",
                        field_type=FieldTypes.HIDDEN,
                        values=["urn:xmpp:http:upload:0"],
                    ),
                    FieldRequest(
                        var="max-file-size", values=[str(self._0363_max_size)]
                    ),
                ],
            )
            query_res.append(dataform)

            return ET.tostring(iq_res)

        else:
            return server_info(element)

    async def handle_items(self, _, element: ET.Element):
        to = element.attrib.get("to")

        if self._pubsub_jid and to == self._pubsub_jid:
            # query = element.find('{http://jabber.org/protocol/disco#items}query')
            # node = query.attrib.get('node')
            items = await self._pubsub.discover_items()

            iq_res, query = iq_skeleton(element, "items")
            for n in items:
                attrib = {"jid": self._pubsub_jid, "node": n["node"]}
                if n.get("name"):
                    attrib["name"] = n["name"]
                ET.SubElement(
                    query, "{http://jabber.org/protocol/disco#items}item", attrib=attrib
                )
            return ET.tostring(iq_res)

        else:
            return server_items(element)
