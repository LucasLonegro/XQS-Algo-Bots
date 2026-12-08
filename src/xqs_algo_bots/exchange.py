"""An asyncio client for LMB order entry and market data.

The client owns one trading session. Strategy methods run on the same event
loop as the feeds. The context manager waits for logon and book snapshots;
a stream failure closes both streams and is reported to the strategy runner.
"""

import asyncio
import logging
import secrets
from collections import defaultdict, deque
from dataclasses import replace
from typing import Iterable

from .market_data import MarketBook
from .models import Book, Credentials, Fill, Level, Order, Side, Trade

_LOG = logging.getLogger(__name__)
_TERMINAL = frozenset({"FILLED", "CANCELED", "EXPIRED", "REJECTED"})


class ExchangeError(RuntimeError):
    """The venue session or its market data is unavailable or inconsistent."""


class LmbExchange:
    def __init__(
        self,
        credentials: Credentials,
        symbols: Iterable[str],
        order_target: str = "127.0.0.1:9100",
        market_target: str = "127.0.0.1:9510",
        depth: int = 10,
        *,
        startup_timeout: float = 10,
        conflation_ms: int = 0,
        history_size: int = 50_000,
        cancel_on_disconnect: bool = True,
        order_credentials=None,
        market_credentials=None,
    ):
        if isinstance(symbols, str):
            symbols = (symbols,)
        self.symbols = tuple(dict.fromkeys(symbols))
        if not self.symbols or any(not symbol for symbol in self.symbols):
            raise ValueError("Provide at least one nonempty symbol")
        if not 0 <= depth <= 10_000 or not 0 <= conflation_ms <= 60_000:
            raise ValueError("Depth must be 0–10,000 and conflation_ms must be 0–60,000")
        if startup_timeout <= 0 or history_size <= 0:
            raise ValueError("Startup timeout and history size must be positive")

        self.credentials = credentials
        self.order_target = order_target
        self.market_target = market_target
        self.startup_timeout = startup_timeout
        self.depth = depth
        self.conflation_ms = conflation_ms
        self.cancel_on_disconnect = cancel_on_disconnect
        self._order_credentials = order_credentials
        self._market_credentials = market_credentials

        self._books = {symbol: MarketBook(symbol, history_size) for symbol in self.symbols}
        self._positions: dict[str, int] = defaultdict(int)
        self._cash_change = 0
        self._orders: dict[int, Order] = {}
        self._active: dict[int, None] = {}
        self._closed_orders: deque[int] = deque()
        self._order_history_limit = history_size
        self._fills: deque[Fill] = deque(maxlen=history_size)
        self._cancels: dict[int, int] = {}
        self._request_by_seq: dict[int, int] = {}
        self._seq_by_request: dict[int, int] = {}
        self._last_id = secrets.randbits(62)
        self._next_seq = 0
        self._server_seq = 0

        self._started = False
        self._closed = False
        self._ready = asyncio.Event()
        self._failure: asyncio.Future[Exception] | None = None
        self._outbound: asyncio.Queue = asyncio.Queue(maxsize=4096)
        self._channels = []
        self._calls = []
        self._tasks: list[asyncio.Task] = []

    async def __aenter__(self) -> "LmbExchange":
        if self._started or self._closed:
            raise ExchangeError("Create a new LmbExchange for each trading session")
        try:
            import grpc
            from lmb.marketdata.v1 import market_data_pb2, market_data_pb2_grpc
            from lmb.orderentry.v1 import order_entry_pb2, order_entry_pb2_grpc
        except ModuleNotFoundError as exc:
            raise ExchangeError(
                "Install gRPC dependencies and run python scripts/generate-protos.py before connecting"
            ) from exc

        self._orders_pb = order_entry_pb2
        self._failure = asyncio.get_running_loop().create_future()
        self._started = True

        try:
            orders = self._channel(grpc, self.order_target, self._order_credentials)
            market = self._channel(grpc, self.market_target, self._market_credentials)
            order_call = order_entry_pb2_grpc.OrderEntryStub(orders).Session()
            self._calls.append(order_call)
            request = market_data_pb2.SubscribeRequest(
                symbols=self.symbols, depth=self.depth, conflation_ms=self.conflation_ms
            )
            market_call = market_data_pb2_grpc.MarketDataStub(market).Subscribe(request)
            self._calls.append(market_call)
            self._start_worker("order entry", self._read_orders, order_call)
            self._start_worker("market data", self._read_market, market_call)

            try:
                async with asyncio.timeout(self.startup_timeout):
                    await self._ready.wait()
            except TimeoutError as exc:
                missing = [symbol for symbol, book in self._books.items() if not book.ready]
                raise ExchangeError(
                    f"LMB startup timed out (logon acknowledged: {bool(self._next_seq)}; "
                    f"missing snapshots: {', '.join(missing) or 'none'})"
                ) from exc
            self._check_running()
        except BaseException:
            await self.close()
            raise
        return self

    async def __aexit__(self, exc_type, exc, tb) -> None:
        await self.close()

    async def close(self) -> None:
        """End the session and apply its configured disconnect policy."""
        if self._closed:
            return
        self._closed = True
        for call in self._calls:
            call.cancel()
        for task in self._tasks:
            task.cancel()
        await asyncio.gather(*self._tasks, return_exceptions=True)
        await asyncio.gather(*(channel.close() for channel in self._channels))

    async def wait_failed(self) -> None:
        """Wait for a stream error and raise it. This wait is safe to cancel."""
        if self._failure is None:
            raise ExchangeError("The exchange has not started")
        error = await asyncio.shield(self._failure)
        raise error

    def book(self, symbol: str) -> Book | None:
        feed = self._books.get(symbol)
        return feed.book if feed and feed.ready else None

    def trades(self, symbol: str) -> tuple[Trade, ...]:
        feed = self._books.get(symbol)
        return tuple(feed.trades) if feed else ()

    def position(self, symbol: str) -> int:
        """Net shares from fills observed during this run."""
        return self._positions.get(symbol, 0)

    @property
    def cash_change(self) -> int:
        """Net cash change in cents from fills observed during this run."""
        return self._cash_change

    def order(self, order_id: int) -> Order | None:
        return self._orders.get(order_id)

    def open_orders(self, symbol: str | None = None) -> tuple[Order, ...]:
        return tuple(
            self._orders[order_id]
            for order_id in self._active
            if symbol is None or self._orders[order_id].symbol == symbol
        )

    def fills(self, symbol: str | None = None) -> tuple[Fill, ...]:
        return tuple(fill for fill in self._fills if symbol is None or fill.symbol == symbol)

    def submit(
        self,
        symbol: str,
        side: Side,
        quantity: int,
        price: int | None = None,
        *,
        ioc: bool = False,
    ) -> int:
        """Queue a limit or market order and return its client order ID."""
        self._check_running()
        if symbol not in self._books:
            raise ValueError(f"{symbol} is not in this client's subscription")
        if type(quantity) is not int or quantity <= 0:
            raise ValueError("Order quantity must be a positive integer in shares")
        if price is not None and (type(price) is not int or price <= 0):
            raise ValueError("Limit price must be a positive integer in cents")

        side = Side(side)
        proto = self._orders_pb
        order_id = self._new_id()
        request = proto.NewOrder(
            cl_ord_id=order_id,
            symbol=symbol,
            side=proto.Side.Value(side.value),
            type=proto.MARKET if price is None else proto.LIMIT,
            tif=proto.IOC if ioc or price is None else proto.DAY,
            quantity=quantity,
            price_cents=price or 0,
            account_id=self.credentials.account_id,
        )
        self._enqueue(order_id, new_order=request)
        self._orders[order_id] = Order(order_id, symbol, side, quantity, price, quantity)
        self._active[order_id] = None
        return order_id

    def cancel(self, order_id: int) -> bool:
        """Queue cancellation of one active order this client submitted."""
        self._check_running()
        order = self._orders.get(order_id)
        if order is None or order_id not in self._active or order.cancel_pending:
            return False
        request_id = self._new_id()
        request = self._orders_pb.CancelOrder(
            cl_ord_id=request_id, orig_cl_ord_id=order_id, symbol=order.symbol
        )
        self._enqueue(request_id, cancel_order=request)
        self._cancels[request_id] = order_id
        self._orders[order_id] = replace(order, cancel_pending=True)
        return True

    def _channel(self, grpc, target, credentials):
        channel = (
            grpc.aio.insecure_channel(target)
            if credentials is None
            else grpc.aio.secure_channel(target, credentials)
        )
        self._channels.append(channel)
        return channel

    def _start_worker(self, name, worker, *args) -> None:
        task = asyncio.create_task(self._run_worker(name, worker, *args), name=f"LMB {name}")
        self._tasks.append(task)

    async def _run_worker(self, name, worker, *args) -> None:
        try:
            await worker(*args)
            raise ExchangeError(f"LMB {name} stream ended")
        except Exception as exc:
            if not self._closed and not self._failure.done():
                error = ExchangeError(f"LMB {name}: {exc}")
                error.__cause__ = exc
                self._failure.set_result(error)
                self._ready.set()
                for call in self._calls:
                    call.cancel()

    def _check_running(self) -> None:
        if self._failure is not None and self._failure.done():
            raise self._failure.result()
        if self._closed or not self._ready.is_set():
            raise ExchangeError("The exchange session is not ready")

    def _mark_ready(self) -> None:
        if self._next_seq and all(feed.ready for feed in self._books.values()):
            self._ready.set()

    def _new_id(self) -> int:
        self._last_id += 1
        return self._last_id

    def _enqueue(self, request_id: int, **body) -> None:
        seq = self._next_seq
        message = self._orders_pb.ClientMessage(seq=seq, **body)
        try:
            self._outbound.put_nowait(message)
        except asyncio.QueueFull as exc:
            raise ExchangeError("LMB outbound order queue is full") from exc
        self._request_by_seq[seq] = request_id
        self._seq_by_request[request_id] = seq
        self._next_seq += 1

    def _forget_request(self, request_id: int) -> None:
        seq = self._seq_by_request.pop(request_id, None)
        if seq is not None:
            self._request_by_seq.pop(seq, None)

    async def _read_market(self, call) -> None:
        async for message in call:
            feed = self._books.get(message.symbol)
            if feed is not None:
                feed.apply(message)
                if not self._ready.is_set():
                    self._mark_ready()

    async def _read_orders(self, call) -> None:
        proto = self._orders_pb
        await call.write(
            proto.ClientMessage(
                logon=proto.Logon(
                    firm_id=self.credentials.firm_id,
                    session_id=self.credentials.session_id,
                    api_key=self.credentials.api_key,
                    cancel_on_disconnect=self.cancel_on_disconnect,
                    next_seq=1,
                )
            )
        )
        async for message in call:
            kind = message.WhichOneof("body")
            seq = self._server_seq + (kind != "heartbeat")
            if message.seq != seq:
                raise ExchangeError(f"Expected server sequence {seq}, received {message.seq}")
            self._server_seq = seq
            if kind == "reject":
                self._reject(message.reject)
            elif kind == "logon_ack" and self._next_seq == 0:
                ack = message.logon_ack
                if ack.session_id != self.credentials.session_id or not ack.next_expected_client_seq:
                    raise ExchangeError("Invalid LMB LogonAck")
                self._next_seq = ack.next_expected_client_seq
                self._start_worker(
                    "order writer",
                    self._write_orders,
                    call,
                    ack.heartbeat_interval_ms,
                )
                self._mark_ready()
            elif kind == "execution_report":
                self._execution(message.execution_report)

    async def _write_orders(self, call, heartbeat_ms: int) -> None:
        proto = self._orders_pb
        heartbeat_seconds = heartbeat_ms / 2000 if heartbeat_ms else 1.0
        while True:
            try:
                async with asyncio.timeout(heartbeat_seconds):
                    message = await self._outbound.get()
            except TimeoutError:
                message = proto.ClientMessage(heartbeat=proto.Heartbeat())
            await call.write(message)

    def _set_order(self, order: Order) -> None:
        self._orders[order.order_id] = order
        if order.status in _TERMINAL and order.order_id in self._active:
            del self._active[order.order_id]
            self._closed_orders.append(order.order_id)
            if len(self._closed_orders) > self._order_history_limit:
                del self._orders[self._closed_orders.popleft()]

    def _reject(self, reject) -> None:
        proto = self._orders_pb
        reason = proto.SessionReject.Reason.Name(reject.reason)
        detail = f"{reason}: {reject.text}" if reject.text else reason
        if (
            self._next_seq == 0
            or reason in {"BAD_SEQUENCE", "AUTH_FAILED", "NOT_LOGGED_ON", "DUPLICATE_SESSION"}
            or "outcome unknown" in reject.text.lower()
        ):
            raise ExchangeError(detail)
        request_id = reject.ref_cl_ord_id or self._request_by_seq.get(reject.ref_seq, 0)
        self._forget_request(request_id)
        canceled_order = self._cancels.pop(request_id, None)
        if canceled_order is not None:
            order = self._orders.get(canceled_order)
            if order is not None:
                self._set_order(replace(order, cancel_pending=False, reason=detail))
        elif request_id in self._active:
            order = self._orders[request_id]
            self._set_order(replace(order, remaining=0, status="REJECTED", reason=detail))
        _LOG.warning("LMB rejected request %s (%s)", request_id, detail)

    def _execution(self, report) -> None:
        proto = self._orders_pb
        request_id = report.cl_ord_id
        self._forget_request(request_id)
        cancel_target = self._cancels.pop(request_id, None)
        order_id = cancel_target or report.orig_cl_ord_id or request_id
        order = self._orders.get(order_id)
        if order is None:
            return

        if report.exec_type == proto.EXEC_CANCEL_REJECTED:
            self._set_order(replace(order, cancel_pending=False, reason=report.reject_reason))
            _LOG.warning("LMB declined cancel for order %s (%s)", order_id, report.reject_reason)
            return
        if order.status in _TERMINAL:
            return

        filled = order.filled
        if report.exec_type in (proto.EXEC_PARTIAL_FILL, proto.EXEC_FILL):
            if report.cum_qty <= filled:
                return
            delta = report.cum_qty - filled
            if report.last_qty != delta:
                raise ExchangeError(f"Missing execution quantity for LMB order {order_id}")
            filled = report.cum_qty
            fill = Fill(
                order_id, order.symbol, order.side, delta, report.last_px_cents,
                report.transact_time_ns, report.match_id,
            )
            self._fills.append(fill)
            self._positions[order.symbol] += order.side.sign * delta
            self._cash_change -= order.side.sign * delta * fill.price

        status = proto.OrdStatus.Name(report.ord_status).removeprefix("STATUS_")
        if report.ord_status == proto.ORD_STATUS_UNSPECIFIED:
            status = order.status
        reason = report.reject_reason or report.cancel_reason
        self._set_order(
            replace(
                order,
                status=status,
                filled=filled,
                remaining=report.leaves_qty,
                cancel_pending=order.cancel_pending and status not in _TERMINAL,
                reason=reason,
            )
        )
        if status == "REJECTED":
            _LOG.warning("LMB rejected order %s (%s)", order_id, reason)
