import asyncio
from xml import sax

from loguru import logger

from pyjabber import AppConfig
from pyjabber.network.parsers.XMLParserServerOutgoing import XMLParserServerOutgoing
from pyjabber.network.protocols.XMLProtocol import XMLProtocol
from pyjabber.network.StreamAlivenessMonitor import StreamAlivenessMonitor
from pyjabber.network.utils.TransportProxy import TransportProxy
from pyjabber.queues.FailedRemoteConnection import FailedRemoteConnectionWrapper
from pyjabber.queues.QueueManager import QueueName, get_queue


class XMLProtocolServerOutgoing(XMLProtocol):
    """Connection opened by this server to a remote one (S2S, initiating side)."""

    def __init__(self, namespace, connection_timeout, host):
        super().__init__(namespace, connection_timeout)
        self._host = host
        self._server_incoming = False
        self._lost = False

    @property
    def remote_host(self) -> str:
        return self._host

    def connection_made(self, transport):
        self._peer = transport.get_extra_info("peername")
        logger.info(f"Connection to <{self._host}> ({self._peer})")

        if AppConfig.app_config.verbose:
            self._transport = TransportProxy(transport, self._peer, server=True)
        else:
            self._transport = transport

        # Registered before the parser sends the stream header, so that the stream
        # negotiation always finds this connection.
        self._task_set.add(
            asyncio.create_task(
                self._connection_manager.connection_server(
                    self._peer, self._transport, self._host
                )
            )
        )

        self._xml_parser = sax.make_parser()
        self._xml_parser.setFeature(sax.handler.feature_namespaces, True)
        self._xml_parser.setFeature(sax.handler.feature_external_ges, False)
        self._xml_parser.setContentHandler(
            XMLParserServerOutgoing(self._transport, self, self._host)
        )

        if self._connection_timeout:
            self._timeout_monitor = StreamAlivenessMonitor(
                timeout=self._connection_timeout, callback=self.connection_timeout
            )

    def close_stream(self):
        """Closes our stream and the connection (connection_lost cleans up)."""
        if self._transport is not None and not self._transport.is_closing():
            self._transport.write(b"</stream:stream>")
            self._transport.close()

    def tls_failed(self, exc: Exception):
        """
        The TLS handshake failed. Python < 3.11 closes the socket without calling
        connection_lost (the TLS session was never established), so it is called
        here; connection_lost ignores the second call of newer versions.
        """
        self.close_stream()
        self.connection_lost(exc)

    def connection_timeout(self):
        logger.info(f"Closing idle connection to <{self._host}>")
        self.close_stream()

    def connection_lost(self, exc):
        """
        Called when the connection to the remote server is closed

        :param exc: Exception that caused the connection to close
        :type exc: Exception
        """
        if self._timeout_flag or self._lost:
            return
        self._lost = True

        logger.info(f"Connection lost to <{self._host}> ({self._peer}): {exc or ''}")

        self._transport = None
        if self._xml_parser:
            self._xml_parser.getContentHandler().cancel_queue_bridge()
        self._xml_parser = None
        if self._timeout_monitor:
            self._timeout_monitor.cancel()

        task = asyncio.create_task(self._connection_closed())
        self._task_set.add(task)
        task.add_done_callback(self._task_set.discard)

    async def _connection_closed(self):
        server = await self._connection_manager.close_server(self._peer)
        if server is not None and not server.ready:
            # The stream was never negotiated (TLS or authentication failed): the
            # stanzas waiting for it are returned to their senders.
            logger.warning(f"Unable to negotiate a stream with <{self._host}>")
            await get_queue(QueueName.CONNECTIONS).put(
                FailedRemoteConnectionWrapper(
                    value=self._host, reason="service-unavailable"
                )
            )
