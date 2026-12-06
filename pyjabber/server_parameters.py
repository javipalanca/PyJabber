import math
import os
import socket
from typing import Dict, List, Optional, Tuple

from attrs import define, field


@define(frozen=True, slots=True)
class Parameters:
    """Server configuration, including bounded client negotiation.

    Explicit startup arguments override PYJABBER_* environment variables, which
    are read once when this object is constructed. Defaults are 100 concurrent
    negotiations, 1024 active plus waiting negotiations, a 60-second deadline
    including queueing, and a 16384 FD soft-limit target. None or zero disables
    FD adjustment. These are not limits on established sessions.
    """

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

    max_concurrent_negotiations: int = field(
        factory=lambda: int(os.environ.get("PYJABBER_NEGOTIATION_CONCURRENCY", "100"))
    )
    max_pending_negotiations: int = field(
        factory=lambda: int(os.environ.get("PYJABBER_NEGOTIATION_CAPACITY", "1024"))
    )
    negotiation_timeout: float = field(
        factory=lambda: float(os.environ.get("PYJABBER_NEGOTIATION_TIMEOUT", "60"))
    )
    fd_limit_target: Optional[int] = field(
        factory=lambda: int(os.environ.get("PYJABBER_FD_LIMIT_TARGET", "16384"))
    )

    def __attrs_post_init__(self):
        """Validate startup settings resolved from arguments or the environment.

        Raises:
            ValueError: If concurrency/capacity is not a positive integer, the
                timeout is not finite and positive, or the FD target is invalid.
        """
        for name in ("max_concurrent_negotiations", "max_pending_negotiations"):
            value = getattr(self, name)
            if type(value) is not int or value < 1:
                raise ValueError(f"{name} must be a positive integer")
        if self.max_pending_negotiations < self.max_concurrent_negotiations:
            raise ValueError("max_pending_negotiations must be at least concurrency")
        if (
            isinstance(self.negotiation_timeout, bool)
            or not isinstance(self.negotiation_timeout, (int, float))
            or not math.isfinite(self.negotiation_timeout)
            or self.negotiation_timeout <= 0
        ):
            raise ValueError("negotiation_timeout must be finite and positive")
        if self.fd_limit_target is not None and (
            type(self.fd_limit_target) is not int or self.fd_limit_target < 0
        ):
            raise ValueError("fd_limit_target must be a non-negative integer or None")
