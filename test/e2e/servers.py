"""pyjabber servers in subprocesses, for the end-to-end tests."""

import json
import os
import shutil
import socket
import subprocess
import sys
import time
from typing import Optional, Tuple

from pyjabber.network import CertGenerator

E2E_PATH = os.path.dirname(os.path.abspath(__file__))

# No HTTP upload: its HTTP server would take the same port in every process.
PLUGINS = [
    "http://jabber.org/protocol/disco#info",
    "http://jabber.org/protocol/disco#items",
    "jabber:iq:register",
    "jabber:x:data",
    "urn:xmpp:ping",
]


def free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def wait_for_port(port: int, process: subprocess.Popen, timeout: float = 30):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if process.poll() is not None:
            raise RuntimeError(f"Server exited with code {process.returncode}")
        try:
            with socket.create_connection(("127.0.0.1", port), timeout=0.5):
                return
        except OSError:
            time.sleep(0.1)
    raise TimeoutError(f"Server not listening on port {port}")


class ServerProcess:
    """A pyjabber server running in a subprocess, listening on 127.0.0.1."""

    def __init__(self, host: str, tmp_path, ca_path=None, **parameters):
        self.host = host
        self.client_port = free_port()
        self.server_port = free_port()
        self.log_path = tmp_path / f"{host}.log"

        # Own cert directory. With ``ca_path``, the CA there (a temporary one,
        # made by the test) signs the certificate of this server, and the server
        # trusts it for S2S. Otherwise the server generates its own local CA.
        cert_path = tmp_path / f"{host}-certs"
        cert_path.mkdir()
        if ca_path is not None:
            for name in (CertGenerator.CA_CERT, CertGenerator.CA_KEY):
                shutil.copy(ca_path / name, cert_path / name)
            parameters.setdefault(
                "s2s_trusted_cas", [str(ca_path / CertGenerator.CA_CERT)]
            )

        self.parameters = {
            "host": host,
            "client_port": self.client_port,
            "server_port": self.server_port,
            "bind_addresses": ["127.0.0.1"],
            "cert_path": str(cert_path),
            "database_in_memory": True,
            "connection_timeout": 60,
            "plugins": PLUGINS,
            **parameters,
        }
        self.process: Optional[subprocess.Popen] = None

    @property
    def s2s_route(self) -> Tuple[str, int]:
        return "127.0.0.1", self.server_port

    def start(self):
        self._log = open(self.log_path, "w")
        self.process = subprocess.Popen(
            [
                sys.executable,
                os.path.join(E2E_PATH, "run_server.py"),
                json.dumps(self.parameters),
            ],
            stdout=self._log,
            stderr=subprocess.STDOUT,
        )
        try:
            wait_for_port(self.client_port, self.process)
            wait_for_port(self.server_port, self.process)
        except (RuntimeError, TimeoutError) as e:
            self._log.flush()
            raise RuntimeError(f"{self.host}: {e}\n{self.log()[-5000:]}") from None

    def stop(self):
        # In-memory database: nothing to save, no need for a graceful stop
        if self.process and self.process.poll() is None:
            self.process.kill()
            self.process.wait()
        self._log.close()

    def log(self) -> str:
        with open(self.log_path) as f:
            return f.read()
