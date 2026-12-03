import asyncio
import ssl
from concurrent.futures import ProcessPoolExecutor
from socket import AddressFamily
from typing import Dict, List, Optional, Tuple

from attrs import define


@define(frozen=True, slots=True)
class AppConfig:
    host: str
    domains: List[str]
    ssl_context: ssl.SSLContext
    ssl_context_s2s: ssl.SSLContext
    connection_timeout: int
    server_port: int
    family: AddressFamily
    config_path: str
    cert_path: str
    root_path: str
    database_path: str
    database_in_memory: bool
    database_purge: bool
    database_debug: bool
    message_persistence: bool
    semaphore: asyncio.Semaphore
    process_pool_exe: ProcessPoolExecutor
    verbose: bool
    plugins: List[str]
    items: dict
    # TLS context of the incoming server-to-server connections: it asks the remote
    # server for its certificate, needed by SASL EXTERNAL (XEP-0178).
    ssl_context_s2s_incoming: Optional[ssl.SSLContext] = None
    # Static routes to remote servers: domain -> (address, port). The domains not
    # listed here are reached through their DNS SRV records, or else on their own
    # name, at the standard port 5269.
    s2s_routes: Dict[str, Tuple[str, int]] = {}
    # Server Dialback (XEP-0220) accepted and used in the S2S connections
    s2s_dialback: bool = False


app_config: Optional[AppConfig] = None
