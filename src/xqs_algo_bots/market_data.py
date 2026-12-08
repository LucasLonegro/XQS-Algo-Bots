"""Translate LMB market data frames into immutable books and recent trades."""

from collections import deque
from dataclasses import replace

from .models import Book, Level, Side, Trade


class MarketBook:
    def __init__(self, symbol: str, history_size: int):
        self.book = Book(symbol)
        self.ready = False
        self.trades: deque[Trade] = deque(maxlen=history_size)
        self._bids: dict[int, Level] = {}
        self._asks: dict[int, Level] = {}
        self._book_seq = 0

    def apply(self, update) -> None:
        kind = update.WhichOneof("body")
        seq = update.md_seq
        if not self.ready and kind != "snapshot":
            return

        # Fan-out emits a fresh snapshot for the new session's instrument definition.
        if self.ready and kind == "snapshot" and seq == 1:
            self._bids.clear()
            self._asks.clear()
            self.trades.clear()
            self._book_seq = 0
            self.book = Book(self.book.symbol, epoch=self.book.epoch + 1)

        changes = {}
        if kind == "snapshot":
            self._bids.clear()
            self._asks.clear()
            snapshot = update.snapshot
            self._apply_levels(self._bids, snapshot.bids)
            self._apply_levels(self._asks, snapshot.asks)
            changes.update(self._levels())
            changes["state"] = snapshot.state
            changes.update(self._reference(snapshot.reference))
            changes["last_close"] = self._close(snapshot.last_close)
            self._book_seq = seq
            self.ready = True
        elif kind == "incremental" and seq > self._book_seq:
            self._apply_levels(self._bids, update.incremental.bid_changes)
            self._apply_levels(self._asks, update.incremental.ask_changes)
            changes.update(self._levels())
            self._book_seq = seq
        elif kind == "trade":
            trade = update.trade
            self.trades.append(
                Trade(
                    self.book.symbol,
                    trade.price_cents,
                    trade.quantity,
                    update.transact_time_ns,
                    Side(trade.aggressor_side) if trade.aggressor_side else None,
                    trade.auction,
                    trade.match_id,
                )
            )
            changes["last_price"] = trade.price_cents
        elif kind == "status":
            changes["state"] = update.status.state
        elif kind == "reference":
            changes.update(self._reference(update.reference))
        elif kind == "close":
            changes["last_close"] = self._close(update.close)

        self.book = replace(
            self.book,
            md_seq=max(seq, self.book.md_seq),
            timestamp_ns=max(update.transact_time_ns, self.book.timestamp_ns),
            **changes,
        )

    def _levels(self) -> dict[str, tuple[Level, ...]]:
        bids = sorted(self._bids, reverse=True)
        asks = sorted(self._asks)
        return {
            "bids": tuple(self._bids[price] for price in bids),
            "asks": tuple(self._asks[price] for price in asks),
        }

    @staticmethod
    def _apply_levels(levels, updates) -> None:
        for level in updates:
            price = level.price_cents
            if level.quantity:
                levels[price] = Level(price, level.quantity, level.order_count)
            else:
                levels.pop(price, None)

    @staticmethod
    def _reference(reference) -> dict[str, int | None]:
        return {
            "reference_price": reference.reference_price_cents if reference.has_reference_price else None,
            "band_low": reference.band_low_cents if reference.has_band else None,
            "band_high": reference.band_high_cents if reference.has_band else None,
        }

    @staticmethod
    def _close(close) -> int | None:
        return close.price_cents if close.has_price else None
