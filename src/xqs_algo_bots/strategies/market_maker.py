"""ABIDES adaptive participation-of-volume market maker for LMB."""

from math import ceil, exp, floor, isfinite
from random import Random
from time import time_ns

from ..exchange import LmbExchange
from ..models import Book, Side, Trade


INITIAL_SPREAD = 50


class AdaptiveMarketMakerAgent:
    """Quote one symbol with passive ladders sized by volume and skewed by inventory.

    The runner samples the continuous book. Prices, spreads and price skews are
    in cents, while quote_interval and volume_window are in seconds. Use a runner
    interval shorter than quote_interval to refill promptly after cancellations.
    """

    def __init__(
        self,
        *,
        pov: float = 0.05,
        min_order_size: int = 20,
        window_size: int | str = 5,
        anchor: str = "middle",
        num_ticks: int = 20,
        level_spacing: float = 0.5,
        quote_interval: float = 1.0,
        volume_window: float | None = None,
        poisson_arrival: bool = True,
        skew_beta: float = 0,
        price_skew_param: float | None = None,
        spread_alpha: float = 0.85,
        backstop_quantity: int = 0,
        min_imbalance: float | None = 0.9,
        max_order_quantity: int = 100_000,
        seed: int | None = None,
    ):
        if anchor not in {"middle", "top", "bottom"}:
            raise ValueError("anchor must be middle, top, or bottom")
        adaptive = window_size == "adaptive"
        if not adaptive and (type(window_size) is not int or window_size < 1):
            raise ValueError("window_size must be a positive number of cents or 'adaptive'")
        if any(type(n) is not int or n < 1 for n in (num_ticks, min_order_size, max_order_quantity)):
            raise ValueError("num_ticks, min_order_size and max_order_quantity must be positive integers")
        if type(backstop_quantity) is not int or not 0 <= backstop_quantity <= max_order_quantity:
            raise ValueError("backstop_quantity must be an integer within the order size limit")
        if min_order_size > max_order_quantity:
            raise ValueError("min_order_size exceeds max_order_quantity")
        if volume_window is None:
            volume_window = quote_interval
        if any(not isfinite(n) or n <= 0 for n in (quote_interval, volume_window, level_spacing)):
            raise ValueError("quote_interval, volume_window and level_spacing must be finite and positive")
        if not 0 <= pov <= 1 or not 0 <= spread_alpha <= 1:
            raise ValueError("pov and spread_alpha must lie between zero and one")
        if min_imbalance is not None and not 0 < min_imbalance <= 1:
            raise ValueError("min_imbalance must be in (0, 1] or disabled")
        if not isfinite(skew_beta) or skew_beta < 0:
            raise ValueError("skew_beta must be finite and nonnegative")
        if price_skew_param is not None and not isfinite(price_skew_param):
            raise ValueError("price_skew_param must be finite")

        self.pov = pov
        self.min_order_size = min_order_size
        self.adaptive = adaptive
        self.window_size = INITIAL_SPREAD if adaptive else window_size
        self.anchor = "middle" if adaptive else anchor
        self.num_ticks = num_ticks
        self.level_spacing = level_spacing
        self.quote_interval = quote_interval
        self.volume_window_ns = round(volume_window * 1_000_000_000)
        self.poisson_arrival = poisson_arrival
        self.skew_beta = skew_beta
        self.price_skew_param = price_skew_param
        self.spread_alpha = spread_alpha
        self.backstop_quantity = backstop_quantity
        self.min_imbalance = min_imbalance
        self.max_order_quantity = max_order_quantity

        self._random = Random(seed)
        self._own_orders: set[int] = set()
        self._waiting_for_cancels = False
        self._next_refresh = 0.0
        self._epoch: int | None = None
        self._last_mid: int | None = None
        self._spread = float(INITIAL_SPREAD)
        self._imbalance_side: Side | None = None

    def on_tick(self, exchange: LmbExchange, symbol: str, now: float) -> None:
        book = exchange.book(symbol)
        if book is None or book.state != "CONTINUOUS":
            return

        if book.epoch != self._epoch:
            self._epoch = book.epoch
            self._last_mid = None
            self._spread = float(INITIAL_SPREAD)
            self._next_refresh = now
            self._imbalance_side = None

        if not self._waiting_for_cancels:
            side = self._get_imbalance_side(book)
            imbalance_started = side is not None and side != self._imbalance_side
            self._imbalance_side = side
            if now < self._next_refresh and not imbalance_started:
                return

        own = [order for order in exchange.open_orders(symbol) if order.order_id in self._own_orders]
        self._own_orders.intersection_update(order.order_id for order in own)
        if own:
            self._waiting_for_cancels = True
            for order in own:
                if not order.cancel_pending:
                    exchange.cancel(order.order_id)
            return
        self._waiting_for_cancels = False

        midpoint = self._midpoint(book)
        if midpoint is None:
            return

        buy_volume, sell_volume = self._transacted_volume(
            exchange.trades(symbol), max(time_ns(), book.timestamp_ns)
        )
        volume = buy_volume + sell_volume
        buy_qty, sell_qty = self._sizes(volume, exchange.position(symbol))
        if self.price_skew_param is not None and volume:
            imbalance = (buy_volume - sell_volume) / volume
            midpoint = int(midpoint + imbalance * self.price_skew_param)

        for side, price, quantity in self._ladder(book, midpoint, buy_qty, sell_qty):
            self._own_orders.add(exchange.submit(symbol, side, quantity, price))
        delay = self.quote_interval
        if self.poisson_arrival:
            delay = self._random.expovariate(1 / delay)
        self._next_refresh = now + delay

    def _get_imbalance_side(self, book: Book) -> Side | None:
        if self.min_imbalance is None:
            return None
        bids = sum(level.quantity for level in book.bids)
        asks = sum(level.quantity for level in book.asks)
        if bids != asks and 1 - min(bids, asks) / max(bids, asks) >= self.min_imbalance:
            return Side.BUY if bids > asks else Side.SELL
        return None

    def _midpoint(self, book: Book) -> int | None:
        bid_level, ask_level = book.best_bid, book.best_ask
        if bid_level is not None and ask_level is not None:
            bid, ask = bid_level.price, ask_level.price
            self._last_mid = (bid + ask) // 2
            if self.adaptive:
                self._spread += self.spread_alpha * (max(ask - bid, 1) - self._spread)
        return self._last_mid or book.reference_price or book.last_price or book.last_close

    def _transacted_volume(self, trades: tuple[Trade, ...], now_ns: int) -> tuple[int, int]:
        cutoff = now_ns - self.volume_window_ns
        buys = sells = 0
        for trade in trades:
            if trade.timestamp_ns < cutoff or trade.auction:
                continue
            if trade.side is Side.BUY:
                buys += trade.quantity
            elif trade.side is Side.SELL:
                sells += trade.quantity
        return buys, sells

    def _sizes(self, volume: int, position: int) -> tuple[int, int]:
        quantity = round(self.pov * volume)
        buy_qty = sell_qty = quantity
        if self.skew_beta:
            logit = max(-60, min(60, self.skew_beta * position))
            sell_fraction = 1 / (1 + exp(-logit))
            buy_qty = floor((1 - sell_fraction) * quantity)
            sell_qty = ceil(sell_fraction * quantity)
        return (
            min(self.max_order_quantity, max(self.min_order_size, buy_qty)),
            min(self.max_order_quantity, max(self.min_order_size, sell_qty)),
        )

    def _ladder(self, book: Book, mid: int, buy_qty: int, sell_qty: int):
        width = self._spread if self.adaptive else self.window_size
        if self.adaptive:
            step = max(1, round(self._spread * self.level_spacing))
        else:
            step = ceil(INITIAL_SPREAD * self.level_spacing)
        if self.anchor == "middle":
            bid, ask = mid - floor(width / 2), mid + ceil(width / 2)
        elif self.anchor == "top":
            bid, ask = mid - width, mid + 1
        else:
            bid, ask = mid - 1, mid + width

        low = max(1, book.band_low or 1)
        high = book.band_high
        if high is not None and high <= low:
            return

        bid, ask = max(bid, low), max(ask, low + 1)
        if high is not None:
            bid, ask = min(bid, high - 1), min(ask, high)
        if book.best_ask is not None:
            bid = min(bid, book.best_ask.price - 1)
        if book.best_bid is not None:
            ask = max(ask, book.best_bid.price + 1)
        bid = min(bid, ask - 1)

        bid_levels = min(self.num_ticks, 1 + (bid - low) // step)
        ask_levels = self.num_ticks if high is None else min(self.num_ticks, 1 + (high - ask) // step)
        for side, start, size, levels in (
            (Side.BUY, bid, buy_qty, bid_levels),
            (Side.SELL, ask, sell_qty, ask_levels),
        ):
            for level in range(levels):
                quantity = self.backstop_quantity if level == levels - 1 else 0
                yield side, start - side.sign * level * step, quantity or size
