"""Where to connect to reach a remote domain (RFC 6120 §3.2)."""

import random
from collections import Counter
from types import SimpleNamespace

import dns.exception
import dns.name
import dns.resolver
import pytest

from pyjabber.network import s2s_resolver as R


def srv(target, port=5269, priority=10, weight=0):
    return SimpleNamespace(
        target=dns.name.from_text(target),
        port=port,
        priority=priority,
        weight=weight,
    )


@pytest.fixture
def dns_answer(monkeypatch):
    """Sets what the SRV lookup answers (records, or an exception to raise)."""
    queries = []

    def set_answer(answer):
        async def lookup(domain):
            queries.append(domain)
            if isinstance(answer, BaseException):
                raise answer
            return answer

        monkeypatch.setattr(R, "_lookup_srv", lookup)
        return queries

    return set_answer


async def test_route_wins(dns_answer):
    queries = dns_answer([srv("xmpp.b.org")])
    routes = {"b.org": ("10.0.0.2", "5279")}
    assert await R.resolve("b.org", routes) == [("10.0.0.2", 5279)]
    assert queries == []


async def test_srv_records_by_priority(dns_answer):
    queries = dns_answer(
        [
            srv("backup.b.org", 5270, priority=20),
            srv("xmpp.b.org", 5269, priority=10),
        ]
    )
    assert await R.resolve("b.org") == [
        ("xmpp.b.org", 5269),
        ("backup.b.org", 5270),
    ]
    assert queries == ["b.org"]


@pytest.mark.parametrize(
    "error",
    [
        dns.resolver.NXDOMAIN(),
        dns.resolver.NoAnswer(),
        dns.exception.Timeout(),
        dns.resolver.NoNameservers(),
        dns.resolver.NoResolverConfiguration(),
        OSError("network unreachable"),
    ],
    ids=lambda e: type(e).__name__,
)
async def test_fallback_to_the_domain(dns_answer, error):
    dns_answer(error)
    assert await R.resolve("b.org") == [("b.org", 5269)]


async def test_service_not_offered(dns_answer):
    dns_answer([srv(".", 0)])
    with pytest.raises(R.ServiceNotOffered):
        await R.resolve("b.org")


@pytest.mark.parametrize("domain", ["localhost", "127.0.0.1", "::1"])
async def test_nothing_to_look_up(dns_answer, domain):
    queries = dns_answer([srv("xmpp.b.org")])
    assert await R.resolve(domain) == [(domain, 5269)]
    assert queries == []


def test_order_within_a_priority_follows_the_weights():
    heavy, light = srv("heavy.", weight=90), srv("light.", weight=10)
    first = Counter(
        R.order_srv_records([light, heavy], random.Random(seed))[0].target.to_text()
        for seed in range(2000)
    )
    assert 0.85 < first["heavy."] / 2000 < 0.95


def test_order_keeps_every_record():
    records = [
        srv("a.", priority=1, weight=0),
        srv("b.", priority=1, weight=0),
        srv("c.", priority=1, weight=5),
        srv("d.", priority=0, weight=1),
    ]
    ordered = R.order_srv_records(records, random.Random(1))
    assert ordered[0].target.to_text() == "d."
    assert sorted(r.target.to_text() for r in ordered) == ["a.", "b.", "c.", "d."]


async def test_real_lookup_uses_the_srv_name(monkeypatch):
    # The query itself (with a fake resolver): name and record type
    asked = []

    class Resolver:
        lifetime = None

        async def resolve(self, name, rdtype):
            asked.append((name, rdtype, self.lifetime))
            raise dns.resolver.NXDOMAIN()

    monkeypatch.undo()  # the real _lookup_srv, not the one of the no_dns fixture
    monkeypatch.setattr(R.dns.asyncresolver, "Resolver", Resolver)
    assert await R.resolve("b.org") == [("b.org", 5269)]
    assert asked == [("_xmpp-server._tcp.b.org.", "SRV", R.DNS_LIFETIME)]
