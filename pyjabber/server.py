import asyncio
import multiprocessing
import os
import signal
import ssl
from concurrent.futures.process import ProcessPoolExecutor
from typing import List, Optional, Tuple

from loguru import logger

from pyjabber import AppConfig
from pyjabber.db.database import DB
from pyjabber.features.presence.PresenceFeature import Presence
from pyjabber.http_server import HttpServer
from pyjabber.network import CertGenerator
from pyjabber.network.NegotiationGate import NegotiationGate
from pyjabber.network.protocols.XMLProtocol import XMLProtocol
from pyjabber.plugins.roster.Roster import Roster
from pyjabber.plugins.xep_0060.xep_0060 import PubSub
from pyjabber.plugins.xep_0363.upload_server import UploadHttpServer
from pyjabber.plugins.xep_0363.xep_0363 import HTTPFieldUpload
from pyjabber.queues.QueueManager import QueueName, get_queue
from pyjabber.queues.workers.MessageQueueWorker import queue_worker
from pyjabber.queues.workers.ServerConnectionWorker import server_connection_worker
from pyjabber.server_parameters import Parameters
from pyjabber.utils import paths
from pyjabber.utils.resources import ensure_file_descriptor_limit
from pyjabber.utils.ServerUtils import setup_query_local_ip
from pyjabber.webpage.adminPage import api_adminpage_app

SERVER_FILE_PATH = os.path.dirname(os.path.abspath(__file__))


class Server:
    """The XMPP server.

    :param param: The configuration of the server
        (:class:`~pyjabber.server_parameters.Parameters`). By default, a server
        for ``localhost`` with the default parameters.
    """

    def __init__(self, param: Optional[Parameters] = None):
        """Prepare the server resources, certificates, and protocol configuration.

        Attempt to raise the process file descriptor limit before creating worker
        processes or network listeners. Share one negotiation gate across incoming
        client connections. Listeners are opened by start.

        Args:
            param: Configuration of the XMPP server and its enabled services.

        Raises:
            SystemExit: If the certificate or trust configuration is invalid.
        """
        param = param if param is not None else Parameters()
        ensure_file_descriptor_limit(param.fd_limit_target)
        self._negotiation_gate = NegotiationGate(
            concurrent=param.max_concurrent_negotiations,
            pending=param.max_pending_negotiations,
            timeout=param.negotiation_timeout,
        )
        # Server
        self._host = param.host
        self._public_ip = setup_query_local_ip()
        self._client_port = param.client_port
        self._server_port = param.server_port
        self._family = param.family
        self._client_listener = None
        self._server_listener = None
        self._http_server = None
        self._http_apps = []
        self._connection_timeout = param.connection_timeout
        self._database_in_memory = param.database_in_memory
        self._bind_addresses = param.bind_addresses

        # Certs
        cert_path, certfile, keyfile = self._setup_certs(param)

        try:
            trusted_cas = CertGenerator.check_trusted_cas(param.s2s_trusted_cas)
        except (OSError, ValueError) as e:
            logger.error(f"Invalid s2s_trusted_cas: {e}")
            raise SystemExit

        try:
            ssl_context = ssl.create_default_context(ssl.Purpose.CLIENT_AUTH)
            ssl_context.load_cert_chain(certfile=certfile, keyfile=keyfile)
        except (OSError, ValueError) as e:  # includes ssl.SSLError
            logger.error(f"Unable to load the certificate {certfile}: {e}")
            raise SystemExit

        # Server-to-server (RFC 6120 §13.7.2, XEP-0178): both ends present their
        # certificate and check the other one, against the system CAs and the CAs
        # explicitly trusted (s2s_trusted_cas). The local CA is not trusted by
        # itself: it only proves something to the servers that chose to trust it.
        #
        # With Server Dialback (XEP-0220), the incoming connections do not ask for
        # the certificate of the remote server: Python cannot ask for it without
        # rejecting the connection when it is not valid for TLS clients (e.g.
        # without clientAuth), which is the case dialback is for. The remote
        # servers authenticate with dialback then. And this server only presents
        # its certificate in the connections it opens if it is valid for that.
        present_cert = not param.s2s_dialback or CertGenerator.has_client_auth(certfile)
        ssl_context_s2s = self._s2s_ssl_context(
            ssl.Purpose.SERVER_AUTH,
            certfile if present_cert else None,
            keyfile if present_cert else None,
            trusted_cas,
        )
        ssl_context_s2s_incoming = self._s2s_ssl_context(
            ssl.Purpose.CLIENT_AUTH, certfile, keyfile, trusted_cas
        )
        if param.s2s_dialback:
            ssl_context_s2s_incoming.verify_mode = ssl.CERT_NONE
            logger.info("Server Dialback (XEP-0220) enabled for S2S")
        else:
            # A remote server without certificate can still connect: it fails SASL
            # EXTERNAL afterwards, with a proper <not-authorized/> answer.
            ssl_context_s2s_incoming.verify_mode = ssl.CERT_OPTIONAL

        domains = ["127.0.0.1", self._host]
        if self._public_ip:
            domains.append(self._public_ip)

        AppConfig.app_config = AppConfig.AppConfig(
            host=param.host,
            domains=domains,
            ssl_context=ssl_context,
            ssl_context_s2s=ssl_context_s2s,
            ssl_context_s2s_incoming=ssl_context_s2s_incoming,
            s2s_routes=dict(param.s2s_routes),
            s2s_dialback=param.s2s_dialback,
            connection_timeout=param.connection_timeout,
            family=self._family,
            server_port=self._server_port,
            database_path=param.database_path,
            database_purge=param.database_purge,
            database_in_memory=self._database_in_memory,
            database_debug=param.database_debug,
            config_path=os.path.join(
                os.path.dirname(os.path.abspath(__file__)), "config/config.yaml"
            ),
            cert_path=cert_path,
            root_path=SERVER_FILE_PATH,
            message_persistence=param.message_persistence or False,
            semaphore=asyncio.Semaphore(multiprocessing.cpu_count()),
            process_pool_exe=ProcessPoolExecutor(multiprocessing.cpu_count()),
            verbose=param.verbose,
            plugins=param.plugins,
            items=param.items,
        )

        # HTTP Server
        if "urn:xmpp:http:upload:0" in param.plugins and "upload.$" in param.items:
            self._http_apps.append(api_adminpage_app())
            self._UploadHttpServer = UploadHttpServer()
            self._http_apps.append(self._UploadHttpServer.get_aiohttp_webapp())
            HTTPFieldUpload(self._UploadHttpServer)

            self._http_server = HttpServer(self._http_apps)

        # Flags
        self._ready = asyncio.Event()

    @property
    def ready(self):
        return self._ready

    @staticmethod
    def _setup_certs(param: Parameters) -> Tuple[str, str, str]:
        """
        The certificate of the server: the one given by the administrator
        (cert_file, key_file), or one generated in the cert path and signed by the
        local CA. Returns the cert path, the certificate and the key files.
        """
        if param.cert_file or param.key_file:
            if not (param.cert_file and param.key_file):
                logger.error("cert_file and key_file must be given together")
                raise SystemExit
            try:
                problems = CertGenerator.check_own_cert(param.host, param.cert_file)
            except (OSError, ValueError) as e:
                logger.error(f"Unable to read the certificate {param.cert_file}: {e}")
                raise SystemExit
            for problem in problems:
                logger.warning(f"Certificate: {problem}")
            logger.info(f"Using the certificate {param.cert_file}")
            cert_path = param.cert_path or os.path.dirname(
                os.path.abspath(param.cert_file)
            )
            return cert_path, param.cert_file, param.key_file

        cert_path = param.cert_path or paths.default_cert_path()
        try:
            if not param.cert_path:
                paths.make_private_dir(cert_path)
            # A CA of its own (generated on the first start) signs the certificate
            # of the host.
            CertGenerator.ensure_ca(cert_path)
            if not CertGenerator.check_hostname_cert_exists(param.host, cert_path):
                CertGenerator.generate_hostname_cert(param.host, cert_path)
        except FileNotFoundError as e:
            logger.error(
                f"{e.__class__.__name__}: Pass an existing directory in your system "
                "to load the certs. "
                f"Closing protocols"
            )
            raise SystemExit
        except PermissionError as e:
            logger.error(f"Unable to write the certificates in {cert_path}: {e}")
            raise SystemExit

        logger.info(
            f"Certificates in {cert_path} (clients that check the certificate of "
            f"the server must trust {CertGenerator.CA_CERT})"
        )
        return (
            cert_path,
            os.path.join(cert_path, f"{param.host}_cert.pem"),
            os.path.join(cert_path, f"{param.host}_key.pem"),
        )

    @staticmethod
    def _s2s_ssl_context(
        purpose: ssl.Purpose,
        certfile: Optional[str],
        keyfile: Optional[str],
        trusted_cas: List[str],
    ) -> ssl.SSLContext:
        context = ssl.create_default_context(purpose)  # with the system CAs
        if certfile:
            context.load_cert_chain(certfile=certfile, keyfile=keyfile)
        for ca_file in trusted_cas:
            context.load_verify_locations(cafile=ca_file)
        return context

    def _listen_addresses(self):
        if self._bind_addresses:
            return list(self._bind_addresses)
        return [self._host, self._public_ip] if self._public_ip else [self._host]

    async def run_server(self):
        """
        Launches the configured protocols, and returns a coroutine.
        """
        try:
            logger.info("Starting protocols...")

            await DB.setup_database()
            if not self._database_in_memory:
                DB.run_db_migrations()

            roster = Roster()
            await roster.start()

            presence = Presence()
            await presence.start()

            pubsub = PubSub()
            await pubsub.start()

            loop = asyncio.get_running_loop()

            try:
                self._client_listener = await loop.create_server(
                    lambda: XMLProtocol(
                        namespace="jabber:client",
                        connection_timeout=self._connection_timeout,
                        negotiation_gate=self._negotiation_gate,
                    ),
                    host=self._listen_addresses(),
                    port=self._client_port,
                    family=self._family,
                )
            except OSError as e:
                logger.error(e)
                self.raise_exit()

            logger.info(f"Client domain => {self._host}")
            logger.info(
                "Server is listening clients on "
                f"{[s.getsockname() for s in self._client_listener.sockets if s]}"
            )

            try:
                self._server_listener = await loop.create_server(
                    lambda: XMLProtocol(
                        namespace="jabber:server",
                        connection_timeout=self._connection_timeout,
                    ),
                    host=self._listen_addresses(),
                    port=self._server_port,
                    family=self._family,
                )
            except OSError as e:
                logger.error(e)
                raise SystemExit

            logger.info(
                "Server is listening servers on "
                f"{[s.getsockname() for s in self._server_listener.sockets if s]}"
            )
            logger.success("Server started...")
            self._ready.set()

            while True:
                # Keep the coroutine alive, to catch the CancelledError exception
                await asyncio.sleep(3600)

        except asyncio.CancelledError:
            logger.info("Stopping server...")

            await DB.close_engine_async()

            if self._client_listener and self._client_listener.is_serving():
                self._client_listener.close()
                await self._client_listener.wait_closed()

            if self._server_listener and self._server_listener.is_serving():
                self._server_listener.close()
                await self._server_listener.wait_closed()

            logger.success("Server stopped...")

    @staticmethod
    def raise_exit(*args) -> Exception:
        """Exception used to signal the safe close of the server"""
        raise SystemExit(1)

    async def start(self):
        """Start the already created and configuration server"""
        _ = get_queue(QueueName.CONNECTIONS)
        _ = get_queue(QueueName.MESSAGES)
        _ = get_queue(QueueName.SERVERS)

        signal.signal(signal.SIGINT, self.raise_exit)
        signal.signal(signal.SIGABRT, self.raise_exit)
        signal.signal(signal.SIGTERM, self.raise_exit)

        tasks = None

        try:
            tasks = [
                asyncio.create_task(queue_worker()),
                asyncio.create_task(server_connection_worker()),
                asyncio.create_task(self.run_server()),
            ]

            if self._http_server:
                tasks.append(asyncio.create_task(self._http_server.start()))

            await asyncio.gather(*tasks)

        except (
            SystemExit,
            KeyboardInterrupt,
            asyncio.CancelledError,
        ) as e:  # pragma: no cover
            logger.trace(f"Signal {e.__class__.__name__} intercepted. Stopping server")

        finally:
            for task in tasks:
                _ = task.cancel()

            await asyncio.gather(*tasks)
