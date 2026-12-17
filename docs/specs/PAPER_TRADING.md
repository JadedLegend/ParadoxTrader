# Paper trading: agents open and close their own trades

Status: **decided by the owner on 2026-12-17:** a trade goes through by itself after the code checks, on
paper only, under one owner switch; each agent's paper account starts at $10,000. Spec merged 2026-12-17. **Phase 1 is built:** `core/trading/broker.py` (the doorway and the practice
broker) and `core/trading/paper.py` (the desk: checks, cash, open, close, expiry), tested offline in
`tests/test_paper_desk.py`. **Phase 2 is split in two** so it does not collide with the witness work in
PR 95. Part one (built): the switch in Settings, one per agent, off on install; and the options view quotes
every held contract by its symbol (`OptionsView(held=...)`, `PaperDesk.held_symbols()`). Part two, after
PR 95: the `trade` and `close` moves on the wake page, positions on the page, and connecting the desk and
its held list to the wakes. No agent can reach the desk yet.

Builds on [`OPTIONS_CALLS.md`](OPTIONS_CALLS.md), the [evaluation protocol](../research/ParadoxEdgeTrader_Evaluation_Protocol.md),
and the kept groundwork in `core/trading/` (mock broker, lineage store, paper lifecycle).

## In plain words

Each agent gets its own paper account and can open and close option trades on its own: Phase 0 of the
owner's original plan. **The owner decided on 2026-12-17 that a trade goes through by itself** once the code
checks pass. Nobody approves each trade. The owner keeps one switch that turns trading off for everyone or
for one agent.

Trades go through one broker doorway. The first venue is a **practice broker** that fills against the
options quotes the agents already see. A real broker plugs into the same doorway later. Alpaca is not
assumed, and the owner picks the broker.

This follows the README's "next useful work" (structured proposals in the existing lineage, defined-risk long
options, a plain-rule comparison) and the `paper-loop.md` brief (extend `LineageStore`, `queue.py` and
`lifecycle.py`; never revive `council.py` or `alpaca.py`).

## The parts

1. **Broker doorway** (`core/trading/broker.py`). It has four operations: submit, look up, cancel, and
   list fills and positions. The practice broker grows out of `mock_broker.py`. A buy fills at the quoted
   ask and a sell at the quoted bid, from the same options view the agent was shown. Every fill is labelled
   "simulated, indicative delayed quote". Only the code calls the doorway. Agents never see keys or broker
   addresses.
2. **Two new moves**, each one of the six per wake:
   - `trade`: open a position from the options line on the page (symbol, expiry, call or put, strike,
     contracts), with a one-line reason and an exit plan (what would prove it wrong, a target, a
     by-when date).
   - `close`: close one of its own open positions, with a one-line reason.
3. **Checks in code, before anything reaches the broker.** A failed check records the reason, and the
   agent sees it on its next page.
   - Paper venue only. Trading is switched on for this agent.
   - Long calls and puts only: buy to open, sell to close. Limit orders only. The existing validator
     already enforces this.
   - The contract was on this wake's options view. Its quote has a known time, not in the future, and is
     no older than the options view's stale limit (30 minutes) at the moment of submission. The snapshot
     the agent saw is kept with the order.
   - Enough paper cash: the cost of the trade is no more than the cash the agent's account has left.
     Cost is limit price × 100 (the contract multiplier) × contracts. Quotes are per share, so leaving
     out the 100 would understate the cost a hundredfold. There are no other caps on trade size or
     count: buying a call or put can lose at most what was paid (owner, 2026-12-17).
   - No duplicate: one move ID gives at most one order. This is the same retry rule as calls.
   - A `trade` move becomes inquiry → proposal → queue row → order. Passing the checks writes the queue
     approval itself, marked "approved by trading rules", so there is still one queue and one record of
     who allowed what. The pilot limits in `lifecycle.py` (Alchemist only, one demo contract) are lifted.
4. **Closing always has a price.** The options view quotes only near-money contracts, so every held
   contract is also quoted on every wake, whatever its strike. If no quote comes back, the close is
   recorded as "no quote, not filled" and the agent can try again. A price is never guessed. Phase 2
   fetches each held contract by its symbol and adds it to the wake's snapshot beside the near-money set.
5. **Expiry.** A position still open at expiry settles at a simulated intrinsic value, taken from the daily
   close `closes.py` already uses (Alpaca's IEX feed), the same way option calls settle now. It is
   labelled simulated, because it is not the official settlement price.
6. **What the agent sees each wake.** Its open positions (entry, current bid/ask, gain or loss so far,
   days left, its own exit plan), and closed results since its last wake. Kept short so it fits within the
   page limit; phase 2 measures this.
7. **What the owner sees.** A Trading page with positions, orders, fills and results per agent. It also
   carries the trading switch, which Settings can set as well.
8. **The record.** The evaluation protocol's minimum record (section 4), using the lineage tables that
   already exist (proposals, orders, fills, positions, gross realized P&L). Costs that are only assumed
   are labelled as assumed, and unknown values stay unknown.

## Rules

- Paper only. No live money, margin, short options or multi-leg orders in this spec.
- Every limit is enforced in code, never by asking the model in a prompt.
- Orders and fills are append-only, and a correction is a new record. The position row is a running total
  kept from the fills. Reopening a contract later reopens that row.
- The trading switch is off on install. Turning it on is the owner's act. The switch stops new trades
  only: an agent can always close what it already holds, in market hours at a fresh quote (owner, 2026-12-17).
- A stop or crash never buys twice. Orders reuse the request rule of one move ID to one order.

## Phases (one PR each)

1. **Engine, offline.** The broker doorway, the practice broker with quote-based fills, the checks, open
   and close through the lineage store, and expiry settlement. Tests only; no agent can reach it yet.
2. **The moves.** `trade` and `close` on the wake page, positions and a quote for every held contract on each wake, the trading switch in
   Settings (off by default).
3. **The Trading page** for the owner: positions, orders, results per agent.
4. **Results back to the agents.** Weekly results per agent next to their calls, and a plain-rule
   comparison (for example "always buy the nearest call"), so any edge is measured honestly.
5. **A real paper broker.** One adapter behind the same doorway, once the owner picks the broker. Its
   keys stay write-only in Settings.

Later, not in this spec: debit spreads and the playbooks in the owner's notes, automatic exits from the
agent's own plan between wakes, forum discussion of trades, and council mode.

## Decided and open

- **Account size: decided.** $10,000 of paper money per agent (owner, 2026-12-17).
- **Limits: decided.** None beyond the cash in the account. No caps on trade size, open positions or
  money at risk (owner, 2026-12-17).
- **The real broker for phase 5: open.** This can wait until phases 1 to 4 run.

## Points found in the code for phase 1 (Claude's review, 2026-12-17; suggestions, not decisions)

Checked against `main` at `c9c6d0a`. These are things the engine will meet in the existing lineage code.

- **Stored cost is per share.** `lineage_positions.cost_basis` adds `price × contracts` without the 100
  (`core/trading/lineage/projections.py:132`), while realized gain or loss does multiply by 100 (line 137). So the
  "money at risk per account" check must multiply the stored cost by 100, the same way the per-trade cost does above.
  A test that pins one open contract at $2.50 to $250 at risk would catch a slip.
- **A worthless expiry cannot be a fill today.** Fill prices must be positive (`decimal_string`, `validation.py:34`;
  `mock_broker.py:50`), and a sell fill below its limit is refused (`projections.py:47-50`). A position that expires
  out of the money settles at 0, so expiry needs its own recorded path (for example a settlement record that closes
  the position at 0 and is labelled simulated), not a pretend close order.
- **One position row per agent and contract.** `UNIQUE(agent_id,symbol)` (`schema.py:33`) and the row keeps a
  running total of realized gain or loss, including across a reopen. Phase 4's weekly results per agent need either a
  replay of the fills in order, or the realized amount written on each closing fill when it is applied.
- **No cash record yet.** Nothing in `core/trading/` holds the $10,000 per agent. The account limits need a balance:
  either a small append-only account ledger, or a balance worked out each time from the starting amount, realized
  results and open cost. Unknown stays unknown: a missing fill leaves the balance marked uncertain, not guessed.
- **Checked and true as written:** long calls and puts only with limit orders (`validation.py:79-81`); the 30-minute
  quote limit (`core/market/options.py:31`); the pilot limits to lift (`lifecycle.py:24`, `:122`, `:129`).

How phase 1 met these points:
- Cash is worked out each time in `PaperDesk._ledger`: $10,000, minus buy fills × 100, plus sell fills × 100, plus
  expiry settlements, minus the full cost of any order not yet confirmed. It never reads `cost_basis`.
- Expiry has its own append-only `paper_settlements` record, which closes the position at intrinsic value, including 0.
- A reopen after a full close reuses the one position row (tested). Phase 4 still needs realized results per close.
