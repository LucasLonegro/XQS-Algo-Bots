"""Single random-side liquidity-taking order from the ABIDES NoiseAgent."""

import math
from random import Random
from typing import TYPE_CHECKING

from ..models import Side
from .prices import bounded_price
from .sizing import OrderSizeSampler

if TYPE_CHECKING:
    from ..exchange import LmbExchange


class NoiseAgent:
    def __init__(
        self,
        *,
        size: int | None = None,
        size_model: str = "rmsc04",
        wake_delay: float = 0.0,
        wake_window: float = 0.0,
        seed_empty_book: bool = False,
        seed: int | None = None,
    ) -> None:
        if not math.isfinite(wake_delay) or wake_delay < 0:
            raise ValueError("wake_delay must be finite and nonnegative")
        if not math.isfinite(wake_window) or wake_window < 0:
            raise ValueError("wake_window must be finite and nonnegative")
        self.rng = Random(seed)
        self.sizes = OrderSizeSampler(self.rng, size=size, size_model=size_model)
        self.wake_delay = wake_delay
        self.wake_window = wake_window
        self.seed_empty_book = seed_empty_book
        self._epoch: int | None = None
        self._wake_at: float | None = None

    def on_tick(self, exchange: "LmbExchange", symbol: str, now: float) -> None:
        book = exchange.book(symbol)
        if book is None or book.state != "CONTINUOUS":
            return

        if self._epoch != book.epoch:
            self._epoch = book.epoch
            delay = self.wake_delay
            if self.wake_window:
                # The ABIDES intraday draws are U-quadratic, favoring the window edges.
                draw = 2 * self.rng.random() - 1
                fraction = (1 + math.copysign(abs(draw) ** (1 / 3), draw)) / 2
                delay += fraction * self.wake_window
            self._wake_at = now + delay
        if self._wake_at is None or now < self._wake_at:
            return
        self._wake_at = None

        side = self.rng.choice((Side.BUY, Side.SELL))
        touch = book.best_ask if side is Side.BUY else book.best_bid
        price = touch.price if touch is not None else None
        if price is None and self.seed_empty_book:
            price = book.reference_price
        quantity = self.sizes.sample()
        if price is not None and quantity > 0:
            exchange.submit(symbol, side, quantity, bounded_price(price, book))
