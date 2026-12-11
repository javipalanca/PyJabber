import asyncio


class StreamAlivenessMonitor:
    """
    This class is a helper to monitor the aliveness of a stream. It will call a callback
    if the stream is not alive after a timeout.

    The timer is a single ``loop.call_later`` handle: resetting it (on every chunk of
    data received) creates no task, and a monitor that is cancelled or garbage collected
    after its event loop was closed (connections still open when a program ends) does
    nothing instead of raising ``RuntimeError: Event loop is closed``.
    """

    __slots__ = ("_timeout", "_timeout_callback", "_timer")

    def __init__(self, timeout=60, callback=None):
        self._timeout = timeout
        self._timeout_callback = callback
        self._timer = None

    def __del__(self):
        self.cancel()

    def _expired(self):
        self._timer = None
        if self._timeout_callback is not None:
            self._timeout_callback()

    def reset(self):
        """
        Reset the timer. Called always after receiving data from the peer
        """
        self.cancel()
        loop = asyncio.get_running_loop()
        self._timer = loop.call_later(self._timeout, self._expired)

    def cancel(self):
        """Stop the timer. Safe to call several times, and after the loop is closed."""
        # getattr: __del__ also runs on instances whose __init__ did not finish
        timer = getattr(self, "_timer", None)
        if timer is None:
            return
        self._timer = None
        try:
            timer.cancel()
        except RuntimeError:  # the event loop is already closed: nothing will run
            pass
