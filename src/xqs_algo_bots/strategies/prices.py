"""Price helpers for strategies placing limit orders."""

from ..models import Book


def bounded_price(price: int, book: Book) -> int:
    price = max(1, book.band_low or 1, price)
    if book.band_high is not None:
        price = min(price, book.band_high)
    return price
