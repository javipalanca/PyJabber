from typing import Callable, Dict, List

import pytest

from pyjabber.network import CertGenerator
from test.e2e.servers import ServerProcess


@pytest.fixture
def start_servers(tmp_path, request) -> Callable[..., List[ServerProcess]]:
    """
    Starts pyjabber servers in subprocesses. ``start_servers({domain: {...}})``
    takes, for each domain, its extra Parameters. With ``federate=True``, each
    server gets an S2S route to the other ones. With ``trust=True``, a temporary
    CA, made for the test, signs the certificates of all of them and all of them
    trust it; otherwise each one generates its own CA, trusted by no one.
    """
    servers: List[ServerProcess] = []

    def start(
        domains: Dict[str, dict], federate: bool = True, trust: bool = True
    ) -> List[ServerProcess]:
        ca_path = None
        if trust:
            ca_path = tmp_path / "test-ca"
            if not ca_path.exists():
                ca_path.mkdir()
                CertGenerator.generate_ca(str(ca_path), name="pyjabber test CA")
        created = [
            ServerProcess(host, tmp_path, ca_path=ca_path, **p)
            for host, p in domains.items()
        ]
        if federate:
            for server in created:
                routes = server.parameters.setdefault("s2s_routes", {})
                for other in created:
                    if other is not server:
                        routes[other.host] = other.s2s_route
        for server in created:
            servers.append(server)
            server.start()
        return created

    yield start

    for server in servers:
        server.stop()

    reports = [getattr(request.node, f"rep_{w}", None) for w in ("setup", "call")]
    if any(r is not None and r.failed for r in reports):
        for server in servers:
            print(f"\n===== {server.host} log =====\n{server.log()[-20000:]}")


@pytest.hookimpl(tryfirst=True, hookwrapper=True)
def pytest_runtest_makereport(item, call):
    outcome = yield
    report = outcome.get_result()
    setattr(item, f"rep_{report.when}", report)
