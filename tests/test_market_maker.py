from dataclasses import replace
import unittest
from unittest.mock import patch

from xqs_algo_bots.models import Book, Level, Order, Side, Trade
from xqs_algo_bots.strategies.market_maker import AdaptiveMarketMakerAgent


class Exchange:
    def __init__(self, book):
        self.snapshot = book
        self.orders = {}
        self.submissions = []
        self.cancellations = []
        self.trade_history = ()
        self.holdings = 0

    def book(self, symbol):
        return self.snapshot

    def open_orders(self, symbol):
        return tuple(self.orders.values())

    def trades(self, symbol):
        return self.trade_history

    def position(self, symbol):
        return self.holdings

    def submit(self, symbol, side, quantity, price):
        order_id = len(self.submissions) + 1
        self.orders[order_id] = Order(order_id, symbol, side, quantity, price, quantity)
        self.submissions.append((side, price, quantity))
        return order_id

    def cancel(self, order_id):
        self.cancellations.append(order_id)
        self.orders[order_id] = replace(self.orders[order_id], cancel_pending=True)
        return True


class AdaptiveMarketMakerTest(unittest.TestCase):
    def test_seed_empty_book_and_wait_for_own_cancel_reports(self):
        exchange = Exchange(Book("TEST", state="CONTINUOUS", reference_price=100, band_low=98, band_high=103))
        exchange.orders[100] = Order(100, "TEST", Side.BUY, 2, 98, 2)
        maker = AdaptiveMarketMakerAgent(num_ticks=2, poisson_arrival=False)

        maker.on_tick(exchange, "TEST", 1.0)
        self.assertEqual(exchange.submissions, [(Side.BUY, 98, 20), (Side.SELL, 103, 20)])

        maker.on_tick(exchange, "TEST", 2.0)
        self.assertEqual(exchange.cancellations, [1, 2])
        del exchange.orders[1]
        maker.on_tick(exchange, "TEST", 2.1)
        self.assertEqual(exchange.cancellations, [1, 2])
        self.assertEqual(len(exchange.submissions), 2)

        del exchange.orders[2]
        maker.on_tick(exchange, "TEST", 2.2)
        self.assertEqual(len(exchange.submissions), 4)
        self.assertIn(100, exchange.orders)

    @patch("xqs_algo_bots.strategies.market_maker.time_ns", return_value=100_000_000_000)
    def test_adaptive_ladder_skews_by_recent_flow_and_inventory(self, _):
        exchange = Exchange(Book(
            "TEST", bids=(Level(9_995, 10),), asks=(Level(10_005, 10),),
            state="CONTINUOUS", timestamp_ns=100_000_000_000,
        ))
        exchange.holdings = 5
        exchange.trade_history = (
            Trade("TEST", 10_000, 1_000, 97_000_000_000, Side.BUY, False, 1),
            Trade("TEST", 10_000, 150, 99_000_000_000, Side.BUY, False, 2),
            Trade("TEST", 10_000, 50, 100_000_000_000, Side.SELL, False, 3),
            Trade("TEST", 10_000, 500, 100_000_000_000, None, True, 4),
        )
        maker = AdaptiveMarketMakerAgent(
            window_size="adaptive", spread_alpha=1.0, num_ticks=2, min_order_size=1,
            pov=0.5, volume_window=2.0, skew_beta=0.2, price_skew_param=2,
            backstop_quantity=17,
        )

        maker.on_tick(exchange, "TEST", 1.0)

        self.assertEqual(exchange.submissions, [
            (Side.BUY, 9_996, 26),
            (Side.BUY, 9_991, 17),
            (Side.SELL, 10_006, 74),
            (Side.SELL, 10_011, 17),
        ])
