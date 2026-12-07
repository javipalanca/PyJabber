"""Bound the work and waiting time of incoming client negotiations."""

import asyncio


class NegotiationCapacityError(Exception):
    """The server cannot admit another pending client negotiation."""


class NegotiationGate:
    """Limit concurrent and pending negotiations for one server instance."""

    def __init__(self, concurrent, pending, timeout):
        """Initialize a per-server gate for incoming client negotiations.

        Args:
            concurrent: Maximum number of negotiations executing simultaneously.
            pending: Maximum combined number of active and queued negotiations.
                Established sessions no longer count toward this capacity.
            timeout: Maximum seconds allowed for queueing and negotiation together.

        Settings are validated by Parameters before constructing the gate.
        """
        self._slots = asyncio.Semaphore(concurrent)
        self._pending = 0
        self._capacity = pending  # Includes queued and active negotiations.
        self._timeout = timeout

    async def run(self, negotiate):
        """Run a negotiation within the concurrency, capacity, and time limits.

        The pending counter and acquired slot are released on completion, failure,
        timeout, or cancellation. Exceptions raised by negotiate are propagated.

        Args:
            negotiate: Zero-argument callable returning an awaitable negotiation.
                It is called only after a concurrency slot is acquired.

        Raises:
            NegotiationCapacityError: If the pending capacity has been reached.
            asyncio.TimeoutError: If the queueing and negotiation deadline expires.
            asyncio.CancelledError: If the caller cancels the negotiation.
        """
        if self._pending >= self._capacity:
            raise NegotiationCapacityError("Too many pending XMPP negotiations")
        self._pending += 1
        try:

            async def admitted():
                """Acquire a slot before invoking the negotiation factory."""
                async with self._slots:
                    await negotiate()

            await asyncio.wait_for(admitted(), timeout=self._timeout)
        finally:
            self._pending -= 1
