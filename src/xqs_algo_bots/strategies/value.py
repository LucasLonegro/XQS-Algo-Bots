"""ABIDES value strategy driven by noisy observations of the venue reference."""

import math
from random import Random
from typing import TYPE_CHECKING

from ..models import Side
from .prices import bounded_price
from .sizing import OrderSizeSampler

if TYPE_CHECKING:
    from ..exchange import LmbExchange


class ValueAgent:
    def __init__(
        self,
        *,
        size: int | None = None,
        size_model: str = "rmsc04",
        arrival_rate: float = 0.0057,
        r_bar: int | None = None,
        kappa: float = 1.67e-6,
        sigma_n: float | None = None,
        sigma_s: float = 1e14,
        forecast_horizon: float = 600.0,
        percent_aggr: float = 0.1,
        depth_spread: int = 2,
        seed: int | None = None,
    ) -> None:
        # Time parameters are measured in seconds. Observation variance is in
        # cents squared, and process variance is in cents squared per second.
        if not math.isfinite(arrival_rate) or arrival_rate <= 0:
            raise ValueError("arrival_rate must be finite and positive")
        if r_bar is not None and (type(r_bar) is not int or r_bar <= 0):
            raise ValueError("r_bar must be a positive integer in cents")
        for name, value in (
            ("kappa", kappa), ("sigma_s", sigma_s), ("forecast_horizon", forecast_horizon),
        ):
            if not math.isfinite(value) or value < 0:
                raise ValueError(f"{name} must be finite and nonnegative")
        if sigma_n is not None and (not math.isfinite(sigma_n) or sigma_n < 0):
            raise ValueError("sigma_n must be finite and nonnegative")
        if not 0 <= percent_aggr <= 1:
            raise ValueError("percent_aggr must lie between 0 and 1")
        if type(depth_spread) is not int or depth_spread < 1:
            raise ValueError("depth_spread must be a positive integer")

        self.rng = Random(seed)
        self.sizes = OrderSizeSampler(self.rng, size=size, size_model=size_model)
        self.arrival_rate = arrival_rate
        self.r_bar = r_bar
        self.kappa = kappa
        self.sigma_n = sigma_n
        self.sigma_s = sigma_s
        self.forecast_horizon = forecast_horizon
        self.percent_aggr = percent_aggr
        self.depth_spread = depth_spread

        self._epoch: int | None = None
        self._arrival = 0.0
        self._last_observation = 0.0
        self._mean = 0.0
        self._estimate = 0.0
        self._variance = 0.0
        self._order_id: int | None = None

    def on_tick(self, exchange: "LmbExchange", symbol: str, now: float) -> None:
        book = exchange.book(symbol)
        if book is None or book.state != "CONTINUOUS":
            return

        observable = book.reference_price or book.last_price or book.midpoint or self.r_bar
        if observable is None:
            return

        if book.epoch != self._epoch:
            self._epoch = book.epoch
            self._arrival = now + self.rng.expovariate(self.arrival_rate)
            self._last_observation = now
            self._mean = self.r_bar or observable
            self._estimate = self._mean
            self._variance = 0.0
        if now < self._arrival:
            return

        if self._order_id is not None:
            for order in exchange.open_orders(symbol):
                if order.order_id == self._order_id:
                    if not order.cancel_pending:
                        exchange.cancel(order.order_id)
                    return
            self._order_id = None

        self._arrival = now + self.rng.expovariate(self.arrival_rate)
        fair_value = self._forecast(observable, now)
        bid, ask = book.best_bid, book.best_ask
        if bid is None or ask is None:
            side = self.rng.choice((Side.BUY, Side.SELL))
            price = fair_value
        else:
            midpoint = (bid.price + ask.price) // 2
            spread = max(1, ask.price - bid.price)
            offset = 0
            if self.rng.random() >= self.percent_aggr:
                offset = self.rng.randrange(self.depth_spread * spread)
            side = Side.SELL if fair_value < midpoint else Side.BUY
            price = bid.price + offset if side is Side.SELL else ask.price - offset

        quantity = self.sizes.sample()
        if quantity > 0:
            self._order_id = exchange.submit(symbol, side, quantity, bounded_price(price, book))

    def _forecast(self, observable: float, now: float) -> int:
        delta = max(0.0, now - self._last_observation)
        self._last_observation = now
        decay = math.exp(-self.kappa * delta)
        prior_estimate = self._mean + decay * (self._estimate - self._mean)
        if self.kappa:
            shock_time = -math.expm1(-2 * self.kappa * delta) / (2 * self.kappa)
        else:
            shock_time = delta
        prior_variance = decay**2 * self._variance + shock_time * self.sigma_s

        noise_variance = self._mean / 100 if self.sigma_n is None else self.sigma_n
        if noise_variance:
            observation = round(self.rng.gauss(observable, math.sqrt(noise_variance)))
            gain = prior_variance / (prior_variance + noise_variance)
            self._estimate = prior_estimate + gain * (observation - prior_estimate)
            self._variance = gain * noise_variance
        else:
            self._estimate = observable
            self._variance = 0.0

        forecast_decay = math.exp(-self.kappa * self.forecast_horizon)
        return round(self._mean + forecast_decay * (self._estimate - self._mean))
