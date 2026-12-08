"""Moving-average momentum adapted from ABIDES JPMorgan Chase."""

from collections import deque
from math import fsum, isfinite
from random import Random

from ..exchange import LmbExchange
from ..models import Side
from .prices import bounded_price
from .sizing import OrderSizeSampler


class MomentumAgent:
    """Compare fast and slow midprice averages and cross the spread at its touch."""

    def __init__(
        self,
        *,
        wake_up_freq: float = 37.0,
        poisson_arrival: bool = True,
        short_window: int = 20,
        long_window: int = 50,
        size: int | None = None,
        size_model: str = "rmsc04",
        min_size: int = 20,
        max_size: int = 50,
        seed: int | None = None,
    ):
        if not isfinite(wake_up_freq) or wake_up_freq <= 0:
            raise ValueError("wake_up_freq must be positive and finite")
        if (
            type(short_window) is not int
            or type(long_window) is not int
            or not 1 <= short_window < long_window
        ):
            raise ValueError("Require integer windows with 1 <= short_window < long_window")

        self.wake_up_freq = wake_up_freq
        self.poisson_arrival = poisson_arrival
        self.short_window = short_window
        self.long_window = long_window
        self._random = Random(seed)
        self._sizes = OrderSizeSampler(
            self._random, size=size, size_model=size_model, min_size=min_size, max_size=max_size
        )
        self._midpoints: deque[float] = deque(maxlen=long_window + 1)
        self._epoch: int | None = None
        self._next_sample = 0.0

    def on_tick(self, exchange: LmbExchange, symbol: str, now: float) -> None:
        book = exchange.book(symbol)
        if book is None or book.state != "CONTINUOUS":
            return
        if book.epoch != self._epoch:
            self._epoch = book.epoch
            self._midpoints.clear()
            self._next_sample = now
        if now < self._next_sample:
            return

        delay = self.wake_up_freq
        if self.poisson_arrival:
            delay = self._random.expovariate(1 / delay)
        self._next_sample = now + delay

        bid, ask = book.best_bid, book.best_ask
        if bid is None or ask is None:
            return
        self._midpoints.append((bid.price + ask.price) / 2)
        # ABIDES begins trading after one more observation than the slow window.
        if len(self._midpoints) <= self.long_window:
            return

        midpoints = list(self._midpoints)
        short_mean = round(fsum(midpoints[-self.short_window:]) / self.short_window, 2)
        long_mean = round(fsum(midpoints[-self.long_window:]) / self.long_window, 2)
        side = Side.BUY if short_mean >= long_mean else Side.SELL
        price = ask.price if side is Side.BUY else bid.price
        size = self._sizes.sample()
        if size > 0 and bounded_price(price, book) == price:
            exchange.submit(symbol, side, size, price)
