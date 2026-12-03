import asyncio
import socket
from typing import Set

from loguru import logger

from pyjabber import AppConfig
from pyjabber.network import s2s_resolver
from pyjabber.network.ConnectionManager import ConnectionManager
from pyjabber.network.protocols.XMLProtocolServerOutgoing import (
    XMLProtocolServerOutgoing,
)
from pyjabber.queues.FailedRemoteConnection import FailedRemoteConnectionWrapper
from pyjabber.queues.QueueManager import QueueName, get_queue

# Kept for compatibility: the port of the fallback process (RFC 6120 §3.2.2)
DEFAULT_S2S_PORT = s2s_resolver.DEFAULT_S2S_PORT
# Time to open the TCP connection to each target of a remote domain
CONNECT_TIMEOUT = 10.0


async def server_connection_worker():
    """
    Returns a coroutine that watches a queue for connection requests to
    external servers (S2S). Each domain is connected in a task of its own, so
    that a slow or unreachable server does not delay the others.
    """
    server_queue = get_queue(QueueName.SERVERS)
    connection_manager = ConnectionManager()
    connecting: Set[str] = set()
    tasks: Set[asyncio.Task] = set()

    try:
        while True:
            host = await server_queue.get()

            # Negotiated or being negotiated: the queued stanzas are sent when
            # it is ready, or returned to their senders if it fails.
            if host in connecting or await connection_manager.has_server_connection(
                host
            ):
                continue

            connecting.add(host)
            task = asyncio.create_task(_connect(host))
            tasks.add(task)
            task.add_done_callback(tasks.discard)
            task.add_done_callback(lambda _, h=host: connecting.discard(h))

    except asyncio.CancelledError:
        for task in tasks:
            task.cancel()


async def _connect(host: str):
    """Connects to the first reachable target of ``host``, or reports the failure."""
    connection_queue = get_queue(QueueName.CONNECTIONS)
    loop = asyncio.get_running_loop()

    try:
        targets = await s2s_resolver.resolve(host, AppConfig.app_config.s2s_routes)
    except s2s_resolver.ServiceNotOffered:
        logger.info(f"<{host}> publishes that it offers no XMPP server service")
        await connection_queue.put(
            FailedRemoteConnectionWrapper(value=host, reason="remote-server-not-found")
        )
        return

    not_found = True
    for address, port in targets:
        try:
            await asyncio.wait_for(
                loop.create_connection(
                    lambda: XMLProtocolServerOutgoing(
                        namespace="jabber:server",
                        host=host,
                        connection_timeout=AppConfig.app_config.connection_timeout,
                    ),
                    host=address,
                    port=port,
                    family=AppConfig.app_config.family,
                ),
                CONNECT_TIMEOUT,
            )
            return  # the protocol negotiates the stream from here
        except socket.gaierror:
            logger.info(f"<{address}> (for <{host}>) not found in the DNS")
        except (OSError, asyncio.TimeoutError) as e:
            not_found = False
            logger.info(f"Unable to connect to <{host}> at {address}:{port}: {e!r}")

    reason = "remote-server-not-found" if not_found else "service-unavailable"
    logger.info(f"Remote server <{host}> unreachable ({reason})")
    await connection_queue.put(FailedRemoteConnectionWrapper(value=host, reason=reason))
