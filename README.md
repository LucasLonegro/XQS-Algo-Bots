# XQS Algo Bots

Trading agents adapted from ABIDES for the sibling LMB venue. The runner opens an LMB order-entry connection per configured session and subscribes to market data for its bots’ symbols.

## Run locally

From `XQS-Algo-Bots`, with Python 3.11 or newer and the sibling LMB venue running:

```sh
python3 -m venv .venv
. .venv/bin/activate
python -m pip install -e '.[codegen]'
python scripts/generate-protos.py
xqs-bots example.toml --probe
xqs-bots example.toml
```

The probe logs on, reads each symbol's snapshot, and disconnects with cancel-on-disconnect disabled. The second command submits orders whenever the symbol is in continuous trading. Stop the runner with Ctrl-C to disconnect its sessions and trigger the gateway's cancel-on-disconnect handling.

The example uses AAPL, four seeded sessions and the standard local endpoints. `credentials_file` is resolved relative to the TOML file and uses the JSON format written by LMB's `scripts/local-seed`. Bots use separate session IDs by default. To share an existing session, set `share_session = true` under `[venue]` and give the bots the same `session_id` and `account_id`. Bots sharing a session see the same position, fills, and open orders. The key stays in the credentials file. `account_id` defaults to 0, as in the LMB smoke client. Use `python scripts/generate-protos.py --lmb /path/to/LMB` for a different LMB checkout.

## Configuration

Each `[[bot]]` selects a strategy, one symbol, a session ID and an `interval` in seconds. Use `[bot.parameters]` immediately beneath the corresponding bot to override its strategy defaults. Prices and price offsets are integer cents, and quantities are shares.

The bots use a real-time clock for decisions, the venue's current reference and price bands, and LMB execution reports for fills and positions. Position and cash-change tracking start with the orders submitted by the current process. The runner exits on loss of either stream. Restarting reconnects the configured sessions with fresh strategy state.

## Strategies

| Strategy | Behavior on LMB | Example parameters |
| --- | --- | --- |
| `market-maker` | Maintains a two-sided quote ladder and sizes from recent trade volume. Cancels its old quotes before replenishing. Uses the venue reference to start an empty book. | `window_size = "adaptive"`, `num_ticks = 10`, `quote_interval = 1.0`, `pov = 0.05` |
| `noise` | Samples one side and size per trading day. Sends a limit order at the opposing touch. | `wake_delay = 3.0`, `wake_window = 0.0`, `seed = 12` |
| `value` | Estimates fair value from noisy observations of the venue reference, then chooses a price relative to the spread. Wakes at exponentially distributed intervals. | `arrival_rate = 0.25`, `forecast_horizon = 600.0`, `percent_aggr = 0.1` |
| `momentum` | Compares short and long moving averages of sampled midpoints and trades at the opposite touch after warm-up. | `wake_up_freq = 1.0`, `short_window = 3`, `long_window = 8` |
| `pov` | Executes a parent order using a fraction of trailing market volume, subject to the remaining target and order size cap. | `direction = "BUY"`, `quantity = 1000`, `pov = 0.1`, `freq = 60.0` |

The example enables the four background strategies and uses faster wakeups for local observation. To enable POV execution, add a separate `[[bot]]` with `strategy = "pov"` and an unused session such as `2002`.

## Tests

Run `python -m unittest discover -s tests` after generating the stubs. The exchange test starts its own loopback gRPC server.

## Sources

The four concrete trading agents come from [ABIDES JPMorgan Chase, commit `f9cbe513`](https://github.com/jpmorganchase/abides-jpmc-public/tree/f9cbe51342b7dedd9587e4e069040d68a5c6477f/abides-markets/abides_markets/agents). The optional POV execution bot is referenced by the RMSC03 configuration. Its implementation comes from [the original ABIDES repo, commit `c4bf1576`](https://github.com/abides-sim/abides/blob/c4bf157678928934417aba6073eb0651aeaf6d15/agent/execution/POVExecutionAgent.py). LMB supplies the exchange, order tracking and market data that the simulator normally provides. License and notices are in [LICENSE-ABIDES](LICENSE-ABIDES) and [NOTICE-ABIDES.txt](NOTICE-ABIDES.txt).
