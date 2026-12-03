import os
import socket
from typing import Dict, List, Optional, Tuple

from attrs import define


@define(frozen=True, slots=True)
class Parameters:
    host: str = "localhost"
    client_port: int = 5222
    server_port: int = 5269
    family: socket.AddressFamily = socket.AF_INET
    connection_timeout: int = 60
    database_path: str = os.path.join(os.getcwd(), "pyjabber.db")
    database_purge: bool = False
    database_in_memory: bool = False
    database_debug: bool = False
    # Directory of the local CA and the generated host certificates. By default,
    # the data directory of the user (see pyjabber.utils.paths).
    cert_path: str = None
    # Certificate (PEM, with its chain) and private key of the host, e.g. from a
    # public CA. When given, no certificate is generated.
    cert_file: Optional[str] = None
    key_file: Optional[str] = None
    message_persistence: bool = True
    verbose: bool = False
    # Addresses the client and server listeners are bound to. By default, the host
    # name and the local IP of the machine.
    bind_addresses: Optional[List[str]] = None
    # Static routes to remote servers (S2S): domain -> (address, port). The domains
    # not listed are reached through their DNS SRV records (_xmpp-server._tcp), or
    # else on their own name, at the standard port 5269.
    s2s_routes: Dict[str, Tuple[str, int]] = {}
    # CA files (PEM) trusted, besides the system CAs, to authenticate remote
    # servers (S2S). E.g. the ca_cert.pem of the other servers of a private network.
    s2s_trusted_cas: List[str] = []
    # Server Dialback (XEP-0220): authenticates the remote servers whose
    # certificate cannot authenticate them (e.g. without clientAuth), through the
    # DNS. Weaker than certificates: disabled by default.
    s2s_dialback: bool = False
    plugins: List[str] = [
        "http://jabber.org/protocol/disco#info",
        "http://jabber.org/protocol/disco#items",
        "http://jabber.org/protocol/pubsub",
        "http://jabber.org/protocol/pubsub#publish",
        "http://jabber.org/protocol/pubsub#subscribe",
        "http://jabber.org/protocol/pubsub#config-node",
        "http://jabber.org/protocol/pubsub#create-nodes",
        "http://jabber.org/protocol/pubsub#delete-nodes",
        "jabber:iq:register",
        "jabber:x:data",
        "urn:xmpp:ping",
        "jabber:iq:rpc",
        "urn:xmpp:http:upload:0",
    ]

    items: Dict[str, Dict[str, str]] = {
        "pubsub.$": {
            "name": "Pubsub Service",
            "category": "pubsub",
            "type": "service",
            "var": "http://jabber.org/protocol/pubsub",
            "extra": {},
        },
        "upload.$": {
            "name": "HTTP File Upload",
            "category": "store",
            "type": "file",
            "var": "urn:xmpp:http:upload:0",
            "extra": {"max-size": 5242880},
        },
    }
