"""Strategy-facing types for LMB. Prices are in cents and sizes are in shares."""

from dataclasses import dataclass, field
from enum import StrEnum


class Side(StrEnum):
    BUY = "BUY"
    SELL = "SELL"

    @property
    def sign(self) -> int:
        return 1 if self is Side.BUY else -1


@dataclass(frozen=True, slots=True)
class Credentials:
    firm_id: int
    session_id: int
    account_id: int
    api_key: str = field(repr=False)


@dataclass(frozen=True, slots=True)
class Level:
    price: int
    quantity: int
    order_count: int = 0


@dataclass(frozen=True, slots=True)
class Book:
    symbol: str
    bids: tuple[Level, ...] = ()
    asks: tuple[Level, ...] = ()
    state: str = ""
    reference_price: int | None = None
    band_low: int | None = None
    band_high: int | None = None
    last_price: int | None = None
    last_close: int | None = None
    epoch: int = 0
    md_seq: int = 0
    timestamp_ns: int = 0

    @property
    def best_bid(self) -> Level | None:
        return self.bids[0] if self.bids else None

    @property
    def best_ask(self) -> Level | None:
        return self.asks[0] if self.asks else None

    @property
    def midpoint(self) -> float | None:
        if self.bids and self.asks:
            return (self.bids[0].price + self.asks[0].price) / 2
        return None


@dataclass(frozen=True, slots=True)
class Trade:
    symbol: str
    price: int
    quantity: int
    timestamp_ns: int
    side: Side | None
    auction: bool
    match_id: int


@dataclass(frozen=True, slots=True)
class Fill:
    order_id: int
    symbol: str
    side: Side
    quantity: int
    price: int
    timestamp_ns: int
    match_id: int


@dataclass(frozen=True, slots=True)
class Order:
    order_id: int
    symbol: str
    side: Side
    quantity: int
    price: int | None
    remaining: int
    filled: int = 0
    status: str = "PENDING"
    cancel_pending: bool = False
    reason: str = ""
