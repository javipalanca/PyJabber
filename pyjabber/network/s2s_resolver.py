"""
Where to connect to reach a remote XMPP domain (RFC 6120 §3.2).

1. A static route (``s2s_routes``) wins.
2. The SRV records ``_xmpp-server._tcp.<domain>``, by priority and weight
   (RFC 2782). A single record with target ``.`` means that the domain offers no
   XMPP service.
3. Without SRV records (or if the lookup fails): the domain itself, port 5269.

The certificate of the remote server is always checked against the domain, never
against the target of an SRV record (RFC 6120 §13.7.2.1).
"""

import ipaddress
import random
from typing import Dict, List, Optional, Sequence, Tuple

import dns.asyncresolver
import dns.exception
import dns.resolver
from loguru import logger

# RFC 6120 §3.2.2: port of the fallback process
DEFAULT_S2S_PORT = 5269
SRV_SERVICE = "_xmpp-server._tcp"
# Time for the whole SRV lookup (all the name servers, retries included)
DNS_LIFETIME = 5.0

Target = Tuple[str, int]


class ServiceNotOffered(Exception):
    """The domain publishes that it offers no XMPP server service (target ".")."""


def _is_ip_address(value: str) -> bool:
    try:
        ipaddress.ip_address(value)
    except ValueError:
        return False
    return True


def order_srv_records(records: Sequence, rng: Optional[random.Random] = None):
    """
    Orders SRV records for connection attempts (RFC 2782): ascending priority;
    within a priority, a random order weighted by the records' weights.
    """
    rng = rng or random.Random()
    ordered = []
    for priority in sorted({r.priority for r in records}):
        group = [r for r in records if r.priority == priority]
        while group:
            total = sum(r.weight for r in group)
            if total == 0:
                chosen = group[rng.randrange(len(group))]
            else:
                point = rng.uniform(0, total)
                running = 0
                chosen = group[-1]
                for record in group:
                    running += record.weight
                    if point <= running and record.weight > 0:
                        chosen = record
                        break
            ordered.append(chosen)
            group.remove(chosen)
    return ordered


async def _lookup_srv(domain: str):
    resolver = dns.asyncresolver.Resolver()
    resolver.lifetime = DNS_LIFETIME
    return await resolver.resolve(f"{SRV_SERVICE}.{domain}.", "SRV")


async def resolve(
    domain: str, routes: Optional[Dict[str, Target]] = None
) -> List[Target]:
    """
    The (host, port) pairs to try, in order, to reach the XMPP server of
    ``domain``. Raises ServiceNotOffered if the domain says it has none.
    """
    if routes and domain in routes:
        address, port = routes[domain]
        return [(address, int(port))]

    fallback = [(domain, DEFAULT_S2S_PORT)]
    if _is_ip_address(domain) or "." not in domain:
        return fallback  # nothing to look up (e.g. "localhost", "127.0.0.1")

    try:
        answer = await _lookup_srv(domain)
    except (dns.resolver.NXDOMAIN, dns.resolver.NoAnswer):
        logger.debug(f"No SRV records for <{domain}>: trying {domain}:5269")
        return fallback
    except (dns.exception.DNSException, OSError) as e:
        # Includes timeouts and a system without resolver configuration
        logger.info(f"SRV lookup for <{domain}> failed ({e!r}): trying {domain}:5269")
        return fallback

    records = list(answer)
    if len(records) == 1 and records[0].target.to_text() == ".":
        raise ServiceNotOffered(domain)

    targets = [
        (r.target.to_text(omit_final_dot=True), int(r.port))
        for r in order_srv_records([r for r in records if r.target.to_text() != "."])
    ]
    logger.debug(f"SRV records for <{domain}>: {targets}")
    return targets or fallback
