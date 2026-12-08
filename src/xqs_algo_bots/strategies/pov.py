"""Participation-of-volume execution adapted from the original ABIDES agent."""

from math import isfinite
from time import time_ns

from ..exchange import LmbExchange
from ..models import Side


_NANOS_PER_SECOND = 1_000_000_000


class POVExecutionAgent:
    """Execute a parent order using a fraction of recently traded volume."""

    def __init__(
        self,
        *,
        direction: str = "BUY",
        quantity: int = 1_200_000,
        pov: float = 0.1,
        freq: float = 60.0,
        lookback_period: float | None = None,
        start_delay: float = 0.0,
        duration: float = 86_400.0,
        trade: bool = True,
        max_order_quantity: int = 100_000,
    ):
        if type(quantity) is not int or quantity <= 0:
            raise ValueError("quantity must be a positive integer")
        if type(max_order_quantity) is not int or max_order_quantity <= 0:
            raise ValueError("max_order_quantity must be a positive integer")
        if not 0 <= pov <= 1:
            raise ValueError("pov must be within [0, 1]")
        lookback = freq if lookback_period is None else lookback_period
        if any(not isfinite(value) or value <= 0 for value in (freq, lookback, duration)):
            raise ValueError("freq, lookback_period, and duration must be positive and finite")
        if not isfinite(start_delay) or start_delay < 0:
            raise ValueError("start_delay must be nonnegative and finite")

        self.direction = Side(direction.upper())
        self.quantity = quantity
        self.pov = pov
        self.freq = freq
        self.lookback_ns = round(lookback * _NANOS_PER_SECOND)
        self.start_delay = start_delay
        self.duration = duration
        self.trade = trade
        self.max_order_quantity = max_order_quantity
        self.executed_quantity = 0
        self._origin: float | None = None
        self._origin_ns = 0
        self._next_slice = 0.0
        self._pending_id: int | None = None

    @property
    def remaining_quantity(self) -> int:
        return self.quantity - self.executed_quantity

    def on_tick(self, exchange: LmbExchange, symbol: str, now: float) -> None:
        # Market orders on LMB are IOC. Wait for the previous child to become
        # terminal before counting its fills and releasing another child.
        if self._pending_id is not None:
            pending = exchange.order(self._pending_id)
            if pending is None or any(
                order.order_id == self._pending_id for order in exchange.open_orders(symbol)
            ):
                return
            self.executed_quantity += pending.filled
            self._pending_id = None

        if not self.trade or self.remaining_quantity <= 0:
            return
        book = exchange.book(symbol)
        if book is None or book.state != "CONTINUOUS":
            return
        if self._origin is None:
            self._origin = now
            self._origin_ns = max(time_ns(), book.timestamp_ns)
            self._next_slice = now + self.start_delay
        elapsed = now - self._origin
        if now < self._next_slice or elapsed >= self.start_delay + self.duration:
            return
        self._next_slice = now + self.freq

        # Advance the market-data clock while the feed is quiet so old prints
        # cannot keep contributing volume indefinitely.
        elapsed_ns = round(elapsed * _NANOS_PER_SECOND)
        as_of = self._origin_ns + elapsed_ns
        if book.timestamp_ns > as_of:
            as_of = book.timestamp_ns
            self._origin_ns = as_of - elapsed_ns
        cutoff = as_of - self.lookback_ns
        traded_volume = sum(
            tick.quantity
            for tick in exchange.trades(symbol)
            if cutoff < tick.timestamp_ns <= as_of
        )
        size = min(
            round(self.pov * traded_volume),
            self.remaining_quantity,
            self.max_order_quantity,
        )
        if size > 0:
            self._pending_id = exchange.submit(symbol, self.direction, size)
