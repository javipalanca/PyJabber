# https://sabre.io/xml/clark-notation/
import re
from typing import Tuple
from xml.etree.ElementTree import Element


def break_down(tag: str) -> Tuple[str, str]:
    """
    Return the namespace and tag separated in a 2-tuple
    :return: (namespace, tag)
    """
    namespace = tag.split("}")[0].replace("{", "")
    tag = tag.split("}")[1]
    return namespace, tag


def clark_from_tuple(tuple: Tuple[str, str]):
    """
    Generate a clark notaion from a tuple in the format (namespace, tag).
    It's also possible to pass a tuple form of only a tag element (tag)
    """
    if tuple[0] is None:
        return f"{tuple[1]}"
    return f"{{{tuple[0]}}}{tuple[1]}"


CONTENT_NAMESPACES = ("jabber:client", "jabber:server")


def update_namespace(ns: str, element: Element):
    """
    Moves a stanza between the content namespaces (jabber:client <-> jabber:server).

    Only the elements in a content namespace (or without one) are changed:
    extension payloads (e.g. jabber:x:data) keep their own namespace.
    """
    if element.tag.startswith("{"):
        current, tag = break_down(element.tag)
        if current not in CONTENT_NAMESPACES:
            return
    else:
        tag = element.tag
    element.tag = f"{{{ns}}}{tag}"

    for child in element:
        update_namespace(ns, child)


def is_clark(tag: str) -> bool:
    """
    Regex to check if a string is in the clark notation format
    """
    return (
        re.match("^\\{[a-zA-Z0-9:/#?=&;.]+?\\}[a-zA-Z_][a-zA-Z0-9_]*$", tag) is not None
    )
