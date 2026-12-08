"""Run configured ABIDES strategies against the LMB gRPC services."""

import argparse
import asyncio
from dataclasses import dataclass
import json
import logging
import math
from pathlib import Path
import signal
import tomllib

from .exchange import LmbExchange
from .models import Credentials

logger = logging.getLogger("xqs_algo_bots")


@dataclass(frozen=True)
class Bot:
    strategy: str
    symbol: str
    credentials: Credentials
    interval: float
    parameters: dict


def read_config(path: Path) -> tuple[dict, list[Bot]]:
    with path.open("rb") as file:
        config = tomllib.load(file)
    venue = config.get("venue", {})
    credentials_file = path.parent / Path(venue["credentials_file"]).expanduser()
    with credentials_file.open(encoding="utf-8") as file:
        sessions = {row["sessionId"]: row for row in json.load(file)["sessions"]}
    bots = []
    session_accounts = {}
    for entry in config.get("bot", []):
        session_id = entry["session_id"]
        account_id = entry.get("account_id", 0)
        if session_id in session_accounts:
            if not venue.get("share_session", False):
                raise ValueError(f"session {session_id} is configured for multiple bots")
            if session_accounts[session_id] != account_id:
                raise ValueError(f"bots sharing session {session_id} must have the same account_id")
        session_accounts[session_id] = account_id
        row = sessions.get(session_id)
        if row is None:
            raise ValueError(f"session {session_id} is missing from the credentials file")
        interval = float(entry["interval"])
        if not math.isfinite(interval) or interval <= 0:
            raise ValueError(f"session {session_id}: interval must be positive and finite")
        symbol = entry["symbol"].strip().upper()
        if not symbol:
            raise ValueError(f"session {session_id}: symbol must be nonempty")
        bots.append(Bot(
            entry["strategy"],
            symbol,
            Credentials(row["firmId"], session_id, account_id, row["apiKey"]),
            interval,
            entry.get("parameters", {}),
        ))
    if not bots:
        raise ValueError("configure at least one [[bot]] entry")
    return venue, bots


async def tick(exchange: LmbExchange, bot: Bot, strategy) -> None:
    loop = asyncio.get_running_loop()
    while True:
        book = exchange.book(bot.symbol)
        if book is not None and book.state == "CONTINUOUS":
            strategy.on_tick(exchange, bot.symbol, loop.time())
        await asyncio.sleep(bot.interval)


async def run_session(
    venue: dict, credentials: Credentials, bots: list[tuple[Bot, object]], probe: bool
) -> None:
    exchange = LmbExchange(
        credentials,
        [bot.symbol for bot, _ in bots],
        order_target=venue.get("order_target", "127.0.0.1:9100"),
        market_target=venue.get("market_target", "127.0.0.1:9510"),
        depth=venue.get("depth", 10),
        cancel_on_disconnect=not probe,
    )
    async with exchange:
        for bot, _ in bots:
            book = exchange.book(bot.symbol)
            if book is None:
                raise RuntimeError(f"No initial snapshot for {bot.symbol}")
            logger.info(
                "%s session %s %s connected, state=%s reference_cents=%s",
                bot.strategy, credentials.session_id, bot.symbol,
                book.state, book.reference_price,
            )
        if probe:
            return

        async with asyncio.TaskGroup() as tasks:
            for bot, strategy in bots:
                tasks.create_task(tick(exchange, bot, strategy))
            tasks.create_task(exchange.wait_failed())


async def run(venue: dict, bots: list[Bot], probe: bool) -> None:
    from .strategies import STRATEGIES

    sessions: dict[Credentials, list[tuple[Bot, object]]] = {}
    for bot in bots:
        strategy_class = STRATEGIES.get(bot.strategy)
        if strategy_class is None:
            names = ", ".join(sorted(STRATEGIES))
            raise ValueError(f"unknown strategy {bot.strategy!r}, choose from {names}")
        strategy = None if probe else strategy_class(**bot.parameters)
        sessions.setdefault(bot.credentials, []).append((bot, strategy))

    loop = asyncio.get_running_loop()
    main_task = asyncio.current_task()
    loop.add_signal_handler(signal.SIGTERM, main_task.cancel)
    try:
        async with asyncio.TaskGroup() as tasks:
            for credentials, group in sessions.items():
                tasks.create_task(run_session(venue, credentials, group, probe))
    finally:
        loop.remove_signal_handler(signal.SIGTERM)


def log_error(error: Exception) -> None:
    if isinstance(error, ExceptionGroup):
        for item in error.exceptions:
            log_error(item)
    else:
        logger.error("%s", error)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("config", type=Path, help="TOML file describing the venue and bots")
    parser.add_argument("--probe", action="store_true", help="log on and read books without submitting orders")
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    try:
        venue, bots = read_config(args.config)
        asyncio.run(run(venue, bots, args.probe))
    except (KeyboardInterrupt, asyncio.CancelledError):
        return 0
    except Exception as error:
        log_error(error)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
