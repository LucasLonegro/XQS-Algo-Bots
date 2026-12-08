"""Exercise the transport with an in-process gRPC venue."""

import asyncio
import unittest

import grpc
from lmb.marketdata.v1 import market_data_pb2 as md
from lmb.marketdata.v1 import market_data_pb2_grpc as md_grpc
from lmb.orderentry.v1 import order_entry_pb2 as oe
from lmb.orderentry.v1 import order_entry_pb2_grpc as oe_grpc

from xqs_algo_bots.exchange import LmbExchange
from xqs_algo_bots.models import Credentials, Side


class OrderService(oe_grpc.OrderEntryServicer):
    def __init__(self):
        self.logon = None
        self.requests = []
        self.heartbeat_seen = asyncio.Event()

    async def Session(self, requests, context):
        first = await anext(requests)
        self.logon = first.logon
        server_seq = 1
        yield oe.ServerMessage(
            seq=server_seq,
            logon_ack=oe.LogonAck(
                session_id=first.logon.session_id,
                next_expected_client_seq=7,
                heartbeat_interval_ms=100,
            ),
        )
        yield oe.ServerMessage(seq=server_seq, heartbeat=oe.Heartbeat())
        async for message in requests:
            kind = message.WhichOneof("body")
            if kind == "heartbeat":
                if message.seq == 0:
                    self.heartbeat_seen.set()
                continue
            self.requests.append(message)
            if kind == "new_order":
                order = message.new_order
                report = oe.ExecutionReport(
                    cl_ord_id=order.cl_ord_id,
                    exec_type=oe.EXEC_PARTIAL_FILL,
                    ord_status=oe.STATUS_PARTIALLY_FILLED,
                    leaves_qty=order.quantity - 2,
                    cum_qty=2,
                    last_qty=2,
                    last_px_cents=order.price_cents,
                )
            else:
                cancel = message.cancel_order
                report = oe.ExecutionReport(
                    cl_ord_id=cancel.cl_ord_id,
                    orig_cl_ord_id=cancel.orig_cl_ord_id,
                    exec_type=oe.EXEC_CANCELED,
                    ord_status=oe.STATUS_CANCELED,
                    cum_qty=2,
                )
            server_seq += 1
            yield oe.ServerMessage(seq=server_seq, execution_report=report)


class MarketService(md_grpc.MarketDataServicer):
    async def Subscribe(self, request, context):
        yield md.MarketDataUpdate(
            symbol=request.symbols[0],
            md_seq=5,
            snapshot=md.BookSnapshot(
                state="CONTINUOUS",
                bids=[md.PriceLevel(price_cents=100, quantity=5)],
                asks=[md.PriceLevel(price_cents=102, quantity=7)],
                reference=md.ReferencePrice(
                    reference_price_cents=101,
                    has_reference_price=True,
                    band_low_cents=90,
                    band_high_cents=110,
                    has_band=True,
                ),
            ),
        )
        await asyncio.Future()


class ExchangeTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.order_service = OrderService()
        server = grpc.aio.server()
        oe_grpc.add_OrderEntryServicer_to_server(self.order_service, server)
        md_grpc.add_MarketDataServicer_to_server(MarketService(), server)
        port = server.add_insecure_port("127.0.0.1:0")
        self.target = f"127.0.0.1:{port}"
        await server.start()
        self.addAsyncCleanup(server.stop, 0)

    async def wait_for_status(self, exchange, order_id, status):
        async with asyncio.timeout(2):
            while exchange.order(order_id).status != status:
                await asyncio.sleep(0.01)

    async def test_logon_market_data_partial_fill_and_cancel(self):
        async with LmbExchange(
            Credentials(100, 1001, 0, "test-key"),
            ["AAPL"],
            order_target=self.target,
            market_target=self.target,
            startup_timeout=2,
        ) as exchange:
            book = exchange.book("AAPL")
            self.assertEqual((book.midpoint, book.band_low, book.band_high), (101, 90, 110))
            self.assertTrue(self.order_service.logon.cancel_on_disconnect)
            order_id = exchange.submit("AAPL", Side.BUY, 5, 100)
            await self.wait_for_status(exchange, order_id, "PARTIALLY_FILLED")
            self.assertEqual(exchange.position("AAPL"), 2)
            self.assertEqual(exchange.cash_change, -200)
            self.assertEqual(exchange.open_orders("AAPL")[0].remaining, 3)
            self.assertTrue(exchange.cancel(order_id))
            self.assertFalse(exchange.cancel(order_id))
            await self.wait_for_status(exchange, order_id, "CANCELED")
            self.assertEqual(exchange.open_orders("AAPL"), ())
            self.assertEqual([msg.seq for msg in self.order_service.requests], [7, 8])
            await asyncio.wait_for(self.order_service.heartbeat_seen.wait(), 2)


if __name__ == "__main__":
    unittest.main()
