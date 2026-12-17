"""The trading desk: each agent opens and closes its own paper trades after code checks.

docs/specs/PAPER_TRADING.md, phase 1: the engine, offline. Nothing an agent can
choose reaches this module yet; phase 2 wires the ``trade`` and ``close`` moves.

- Paper only. The broker must say ``paper = True``, and every fill is simulated
  against the indicative delayed quote the agent was shown.
- The owner's switch is passed in and fails closed: anything but True is off.
  It stops new trades only; an agent can always close what it holds.
- The checks run in code, never in a prompt. A failed check is recorded with
  its reason, so the agent can be shown it on its next page.
- Cash is the only limit (owner, 2026-12-17): each agent starts with $10,000,
  and a trade's cost (price x 100 x contracts) must fit in what is left.
- One move ID gives at most one decision and one order. The decision is written
  before any order is prepared; a retry continues from it and never re-checks a
  newer quote, so a stop or crash never buys twice.
- Expiry settles at a simulated intrinsic value from the underlying's daily
  close. It is labelled simulated: it is not the official settlement price.

No runtime, provider, market-data or network imports belong here; the frozen
options record, the clock, the switch and the closing price are passed in.
"""
from __future__ import annotations

from datetime import date, datetime, timezone
from decimal import Decimal, InvalidOperation, localcontext
import json
import re
from zoneinfo import ZoneInfo

from .broker import FILL_LABEL
from .lifecycle import RulesLifecycle
from .lineage.errors import LineageAccessError, LineageConflict, LineageError
from .lineage.store import _event, _now
from .lineage.validation import canonical_json, text, validate_structure
from .mock_broker import BrokerUnavailable, MockBroker

STARTING_CASH = Decimal("10000")
MULTIPLIER = 100
# Equal to core.market.options.STALE_QUOTE_SECONDS; a test keeps the two the same.
STALE_QUOTE_SECONDS = 30 * 60
RULES_NOTE = "approved by trading rules"
SETTLEMENT_LABEL = "simulated intrinsic value from the underlying's daily close; not the official settlement price"
LINE_CHARS = 300
EASTERN = ZoneInfo("America/New_York")
TERMINAL = frozenset({"filled", "rejected", "canceled"})
_OCC = re.compile(r"([A-Z][A-Z0-9]{0,5})(\d{6})([CP])(\d{8})")

# What each refusal means, in the words the agent will be shown in phase 2.
REFUSALS = {
    "trading_off": "trading is switched off",
    "invalid_choice": "the choice was not a valid trade or close",
    "market_closed": "options were not open on this wake",
    "not_on_view": "that contract was not on this wake's options line",
    "quote_stale": "that contract's quote had no time, a future time, or was older than 30 minutes",
    "no_quote": "no quote, not filled",
    "not_enough_cash": "the trade costs more than the paper cash left",
    "not_held": "you hold none of that contract",
    "expired": "that contract has expired",
    "close_pending": "a close for that contract is still in progress",
}
# A move accepted but never confirmed by the venue lapses, instead of being sent late, when one of
# these is true at the retry: the switch is off, the quote it was decided on is stale, or the
# contract has expired. Nothing is bought or sold, and any cash set aside is released.
LAPSES = {"trading_off": "the move lapsed: trading was switched off before it was sent",
          "quote_stale": "the move lapsed: its quote went stale before it was sent",
          "expired": "the move lapsed: the contract expired before it was sent"}

_SCHEMA = (
    """CREATE TABLE IF NOT EXISTS paper_moves (
        agent_id TEXT NOT NULL, move_id TEXT NOT NULL,
        kind TEXT NOT NULL CHECK(kind IN ('trade','close')),
        outcome TEXT NOT NULL CHECK(outcome IN ('accepted','refused')),
        reason_code TEXT NOT NULL, symbol TEXT, qty INTEGER, limit_price TEXT,
        structure TEXT, view TEXT, plan TEXT, reason TEXT NOT NULL, inquiry_id TEXT,
        created_at TEXT NOT NULL,
        PRIMARY KEY(agent_id, move_id))""",
    """CREATE TABLE IF NOT EXISTS paper_settlements (
        agent_id TEXT NOT NULL, symbol TEXT NOT NULL, position_id TEXT NOT NULL, expiry TEXT NOT NULL,
        close_date TEXT NOT NULL,
        qty INTEGER NOT NULL CHECK(qty>0), underlying_close TEXT NOT NULL, intrinsic TEXT NOT NULL,
        value TEXT NOT NULL, realized_pnl TEXT NOT NULL, label TEXT NOT NULL, settled_at TEXT NOT NULL,
        PRIMARY KEY(agent_id, symbol))""",
    """CREATE TABLE IF NOT EXISTS paper_lapses (
        agent_id TEXT NOT NULL, move_id TEXT NOT NULL, reason_code TEXT NOT NULL, created_at TEXT NOT NULL,
        PRIMARY KEY(agent_id, move_id))""",
)


def _ensure_schema(conn):
    for statement in _SCHEMA:
        conn.execute(statement)
    for table in ("paper_moves", "paper_settlements", "paper_lapses"):
        for action in ("UPDATE", "DELETE"):
            conn.execute(f"CREATE TRIGGER IF NOT EXISTS {table}_no_{action.lower()} BEFORE {action} ON {table} "
                         "BEGIN SELECT RAISE(ABORT, 'paper trading history is append-only'); END")


def _text_out(value):
    result = format(value, "f")
    if "." in result:
        result = result.rstrip("0").rstrip(".")
    return "0" if value == 0 else result


def _decimal(value):
    """A finite Decimal from a number or numeric string, or None. Floats go through str()."""
    if isinstance(value, bool) or not isinstance(value, (int, float, str, Decimal)):
        return None
    try:
        number = Decimal(str(value))
    except InvalidOperation:
        return None
    return number if number.is_finite() else None


def _aware(moment, name):
    if not isinstance(moment, datetime) or moment.tzinfo is None:
        raise LineageError(f"{name} must be a timezone-aware datetime")
    return moment.astimezone(timezone.utc)


def _quote_time(value):
    if not isinstance(value, str):
        return None
    try:
        moment = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    return moment.astimezone(timezone.utc) if moment.tzinfo is not None else None


def _line(value, name):
    if not isinstance(value, str) or not value.strip() or len(value) > LINE_CHARS or any(ord(c) < 32 for c in value):
        raise ValueError(name)
    return value


def _occ(symbol):
    matched = _OCC.fullmatch(symbol or "")
    if not matched:
        raise LineageError("invalid option symbol")
    underlying, yymmdd, kind, strike = matched.groups()
    expiry = date(2000 + int(yymmdd[:2]), int(yymmdd[2:4]), int(yymmdd[4:]))
    return underlying, expiry, "call" if kind == "C" else "put", Decimal(strike) / 1000


def _structure(contract, underlying, *, side, qty, limit):
    _, expiry, option_type, strike = _occ(contract["symbol"])
    return validate_structure({
        "symbol": contract["symbol"], "underlying": underlying, "expiry": expiry.isoformat(),
        "option_type": option_type, "strike": _text_out(strike), "side": side,
        "intent": "open" if side == "buy" else "close", "qty": qty, "order_type": "limit",
        "limit_price": _text_out(limit), "multiplier": MULTIPLIER})


class PaperDesk:
    """Opens, closes and settles each agent's own paper positions on one paper broker."""

    def __init__(self, store, broker, *, enabled):
        # Until phase 5 adds a real paper adapter, the lifecycle runs on the mock venue only.
        if not isinstance(broker, MockBroker) or getattr(broker, "paper", False) is not True:
            raise LineageAccessError("the trading desk requires a paper broker")
        if not callable(enabled):
            raise LineageError("the trading switch must be a callable")
        self.store = store
        self.broker = broker
        self._enabled = enabled

    # -- reading --------------------------------------------------------------

    def _switched_on(self, agent_id):
        try:
            return self._enabled(agent_id) is True
        except Exception:
            return False  # A switch that cannot be read is off.

    def _connection(self):
        return self.store._connection()

    @staticmethod
    def _result_id(conn, agent_id, key):
        row = conn.execute("SELECT result_id FROM lineage_operations WHERE agent_id=? AND operation_key=? LIMIT 1",
                           (agent_id, key)).fetchone()
        return None if row is None else row["result_id"]

    def _ledger(self, conn, agent_id):
        """Cash, held and in-flight contracts from this desk's own records only."""
        _ensure_schema(conn)
        with localcontext() as context:
            context.prec = 60
            cash = STARTING_CASH
            held, closing, entries = {}, {}, {}
            lapsed = {row["move_id"] for row in conn.execute("SELECT move_id FROM paper_lapses WHERE agent_id=?", (agent_id,))}
            moves = conn.execute("SELECT * FROM paper_moves WHERE agent_id=? AND outcome='accepted' "
                                 "ORDER BY created_at, move_id", (agent_id,)).fetchall()
            for move in moves:
                proposal_id = self._result_id(conn, agent_id, f"paper:{move['move_id']}:proposal")
                order = None if proposal_id is None else conn.execute(
                    "SELECT status,filled_qty FROM lineage_orders WHERE proposal_id=? LIMIT 1", (proposal_id,)).fetchone()
                fills = [] if proposal_id is None else conn.execute(
                    "SELECT qty,price FROM lineage_fills WHERE proposal_id=? AND agent_id=?", (proposal_id, agent_id)).fetchall()
                filled = sum(row["qty"] for row in fills)
                value = sum((Decimal(row["price"]) * row["qty"] for row in fills), Decimal(0)) * MULTIPLIER
                done = move["move_id"] in lapsed or (order is not None and order["status"] in TERMINAL)
                in_flight = 0 if done else move["qty"] - filled
                symbol = move["symbol"]
                if move["kind"] == "trade":
                    cash -= value + Decimal(move["limit_price"]) * MULTIPLIER * in_flight
                    held[symbol] = held.get(symbol, 0) + filled
                    if filled:
                        # The latest trade that bought something: adding to a position replaces the
                        # exit plan shown, and a close joins that trade's inquiry. Every earlier
                        # plan stays in paper_moves and in its own inquiry.
                        entries[symbol] = move
                else:
                    cash += value
                    held[symbol] = held.get(symbol, 0) - filled
                    closing[symbol] = closing.get(symbol, 0) + in_flight
            for row in conn.execute("SELECT symbol,qty,value FROM paper_settlements WHERE agent_id=?", (agent_id,)):
                cash += Decimal(row["value"])
                held[row["symbol"]] = held.get(row["symbol"], 0) - row["qty"]
        return cash, held, closing, entries

    def held_symbols(self):
        """Every contract any agent holds now, so each wake can quote it whatever its strike."""
        # One pass in SQL over fills and settlements, the same sums _ledger makes per agent.
        with self._connection() as conn:
            _ensure_schema(conn)
            rows = conn.execute(
                "SELECT agent_id, symbol, SUM(qty) AS qty FROM ("
                " SELECT m.agent_id, m.symbol, CASE m.kind WHEN 'trade' THEN f.qty ELSE -f.qty END AS qty"
                " FROM paper_moves m"
                " JOIN lineage_operations o ON o.agent_id=m.agent_id"
                "  AND o.operation_key='paper:' || m.move_id || ':proposal'"
                " JOIN lineage_fills f ON f.proposal_id=o.result_id AND f.agent_id=m.agent_id"
                " WHERE m.outcome='accepted'"
                " UNION ALL SELECT agent_id, symbol, -qty FROM paper_settlements"
                ") GROUP BY agent_id, symbol HAVING SUM(qty) > 0").fetchall()
        return sorted({row["symbol"] for row in rows})

    def account(self, agent_id):
        """The agent's paper account: cash left, open positions with their exit plans, realized gains."""
        self.store._agent(agent_id)
        with self._connection() as conn:
            cash, held, closing, entries = self._ledger(conn, agent_id)
            positions = []
            for symbol, qty in sorted(held.items()):
                if qty <= 0:
                    continue
                row = conn.execute("SELECT average_entry_price FROM lineage_positions WHERE agent_id=? AND symbol=? LIMIT 1",
                                   (agent_id, symbol)).fetchone()
                entry = entries[symbol]
                _, expiry, option_type, strike = _occ(symbol)
                positions.append({"symbol": symbol, "contracts": qty, "closing": closing.get(symbol, 0),
                                  "option_type": option_type, "strike": _text_out(strike), "expiry": expiry.isoformat(),
                                  "average_entry_price": None if row is None else row["average_entry_price"],
                                  "plan": json.loads(entry["plan"]) if entry["plan"] else None,
                                  "reason": entry["reason"]})
            realized = Decimal(0)
            for row in conn.execute("SELECT gross_realized_pnl FROM lineage_positions WHERE agent_id=?", (agent_id,)):
                realized += Decimal(row["gross_realized_pnl"])
        return {"agent_id": agent_id, "starting_cash": _text_out(STARTING_CASH), "cash": _text_out(cash),
                "positions": positions, "gross_realized_pnl": _text_out(realized)}

    def refusals(self, agent_id, *, since=None):
        """This agent's refused moves, oldest first, with the reason it will be shown."""
        self.store._agent(agent_id)
        with self._connection() as conn:
            _ensure_schema(conn)
            rows = conn.execute("SELECT move_id,kind,reason_code,symbol,created_at FROM paper_moves "
                                "WHERE agent_id=? AND outcome='refused' AND created_at>? ORDER BY created_at, move_id",
                                (agent_id, since or "")).fetchall()
        return [dict(row, reason=REFUSALS[row["reason_code"]]) for row in rows]

    # -- deciding -------------------------------------------------------------

    def _decide(self, agent_id, move_id, kind, decide):
        """Return the move's first decision, writing it if this is the first time.

        ``decide(conn)`` runs inside the same transaction as the cash and holding
        reads, so two moves can never both spend the same cash."""
        self.store._agent(agent_id)
        text(move_id, "move_id", maximum=150, empty=False)
        with self._connection() as conn:
            _ensure_schema(conn)
            row = conn.execute("SELECT * FROM paper_moves WHERE agent_id=? AND move_id=? LIMIT 1",
                               (agent_id, move_id)).fetchone()
            if row is not None:
                if row["kind"] != kind:
                    raise LineageConflict("move ID already used for a different move")
                return dict(row), False
            fields = decide(conn)
            values = {"agent_id": agent_id, "move_id": move_id, "kind": kind, "symbol": None, "qty": None,
                      "limit_price": None, "structure": None, "view": None, "plan": None, "reason": "",
                      "inquiry_id": None, "created_at": _now(), **fields}
            columns = ",".join(values)
            conn.execute(f"INSERT INTO paper_moves ({columns}) VALUES ({','.join('?' * len(values))})",
                         tuple(values.values()))
            return values, True

    @staticmethod
    def _refuse(code, **fields):
        return {"outcome": "refused", "reason_code": code, **fields}

    @staticmethod
    def _quoted(options, symbol, now, *, price_key):
        """The contract's quote from this wake's view, or a refusal code."""
        if not isinstance(options, dict) or options.get("status") != "open":
            return None, "market_closed"
        near, held = options.get("contracts", []), options.get("held", [])
        if not isinstance(near, list) or not isinstance(held, list):
            return None, "not_on_view"
        rows = near + held
        contract = next((c for c in rows if isinstance(c, dict) and c.get("symbol") == symbol), None)
        if contract is None:
            return None, "not_on_view"
        quoted = _quote_time(contract.get("quote_time"))
        if contract.get("stale", False) is not False or quoted is None or not 0 <= (now - quoted).total_seconds() <= STALE_QUOTE_SECONDS:
            return None, "quote_stale"
        price = _decimal(contract.get(price_key))
        if price is None or price <= 0:
            return None, "no_quote"
        return dict(contract, **{price_key: _text_out(price)}), None

    @staticmethod
    def _view(options, contract):
        """The options view the agent saw, kept with the decision, and the quote used."""
        return canonical_json({"view": options, "contract": contract, "label": FILL_LABEL})

    def open_trade(self, agent_id, move_id, choice, options, *, now):
        """A ``trade`` move: buy to open one listed call or put at its quoted ask."""
        now = _aware(now, "now")

        def decide(conn):
            if not self._switched_on(agent_id):
                return self._refuse("trading_off")
            try:
                if not isinstance(choice, dict):
                    raise ValueError("choice")
                underlying = choice.get("underlying")
                if not isinstance(underlying, str) or not re.fullmatch(r"[A-Z][A-Z0-9]{0,5}", underlying):
                    raise ValueError("underlying")
                expiry = date.fromisoformat(choice.get("expiry"))
                option_type = choice.get("option_type")
                strike = _decimal(choice.get("strike"))
                contracts = choice.get("contracts")
                if option_type not in ("call", "put") or strike is None or strike <= 0:
                    raise ValueError("contract")
                if type(contracts) is not int or not 1 <= contracts <= 1000000:
                    raise ValueError("contracts")
                reason = _line(choice.get("reason"), "reason")
                plan = choice.get("plan")
                if not isinstance(plan, dict) or set(plan) != {"wrong_if", "target", "by"}:
                    raise ValueError("plan")
                plan = {"wrong_if": _line(plan["wrong_if"], "wrong_if"), "target": _line(plan["target"], "target"),
                        "by": date.fromisoformat(plan["by"]).isoformat()}
            except (ValueError, TypeError):
                return self._refuse("invalid_choice")
            if strike * 1000 != int(strike * 1000) or strike * 1000 >= 10 ** 8:
                return self._refuse("invalid_choice")
            symbol = (f"{underlying}{expiry.strftime('%y%m%d')}{'C' if option_type == 'call' else 'P'}"
                      f"{int(strike * 1000):08d}")
            if isinstance(options, dict) and options.get("symbol") not in (None, underlying):
                return self._refuse("not_on_view", symbol=symbol, reason=reason)
            if now.astimezone(EASTERN).date() > expiry:
                return self._refuse("expired", symbol=symbol, reason=reason)
            contract, refusal = self._quoted(options, symbol, now, price_key="ask")
            if refusal:
                return self._refuse(refusal, symbol=symbol, reason=reason)
            ask = Decimal(contract["ask"])
            structure = _structure(contract, underlying, side="buy", qty=contracts, limit=ask)
            cash, _, _, _ = self._ledger(conn, agent_id)
            if ask * MULTIPLIER * contracts > cash:
                return self._refuse("not_enough_cash", symbol=symbol, qty=contracts, limit_price=structure["limit_price"],
                                    reason=reason)
            return {"outcome": "accepted", "reason_code": "ok", "symbol": symbol, "qty": contracts,
                    "limit_price": structure["limit_price"], "structure": canonical_json(structure),
                    "view": self._view(options, contract), "plan": canonical_json(plan), "reason": reason}

        return self._act(agent_id, *self._decide(agent_id, move_id, "trade", decide), now)

    def close_trade(self, agent_id, move_id, choice, options, *, now):
        """A ``close`` move: sell to close the agent's own position at the quoted bid.

        The owner's switch stops new trades only (owner, 2026-12-17): an agent can always
        close what it holds, during market hours and at a fresh quote like any close."""
        now = _aware(now, "now")

        def decide(conn):
            try:
                if not isinstance(choice, dict):
                    raise ValueError("choice")
                symbol = choice.get("symbol")
                underlying, expiry, _, _ = _occ(symbol)
                reason = _line(choice.get("reason"), "reason")
                contracts = choice.get("contracts")
                if contracts is not None and (type(contracts) is not int or contracts < 1):
                    raise ValueError("contracts")
            except (ValueError, TypeError, LineageError):
                return self._refuse("invalid_choice")
            _, held, closing, entries = self._ledger(conn, agent_id)
            if held.get(symbol, 0) <= 0:
                return self._refuse("not_held", symbol=symbol, reason=reason)
            if now.astimezone(EASTERN).date() > expiry:
                return self._refuse("expired", symbol=symbol, reason=reason)
            free = held[symbol] - closing.get(symbol, 0)
            if free <= 0 or (contracts is not None and contracts > free):
                return self._refuse("close_pending" if free <= 0 else "invalid_choice", symbol=symbol, reason=reason)
            qty = free if contracts is None else contracts
            contract, refusal = self._quoted(options, symbol, now, price_key="bid")
            if refusal in ("market_closed", "not_on_view"):
                refusal = "no_quote"  # A held contract with no quote back: no quote, not filled.
            if refusal:
                return self._refuse(refusal, symbol=symbol, qty=qty, reason=reason)
            structure = _structure(contract, underlying, side="sell", qty=qty, limit=Decimal(contract["bid"]))
            inquiry_id = self._result_id(conn, agent_id, f"paper:{entries[symbol]['move_id']}:inquiry")
            if inquiry_id is None:
                raise LineageConflict("the opening trade has no inquiry")
            return {"outcome": "accepted", "reason_code": "ok", "symbol": symbol, "qty": qty,
                    "limit_price": structure["limit_price"], "structure": canonical_json(structure),
                    "view": self._view(options, contract), "reason": reason, "inquiry_id": inquiry_id}

        return self._act(agent_id, *self._decide(agent_id, move_id, "close", decide), now)

    # -- acting -----------------------------------------------------------------

    def _carry_out(self, agent_id, move):
        """Take an accepted decision through inquiry, proposal, rules approval and the broker.

        Every step is keyed by the move ID, so a retry picks up where a stop left
        off and the broker is asked about the same client order, never a new one."""
        result = {"move_id": move["move_id"], "kind": move["kind"], "symbol": move["symbol"], "qty": move["qty"],
                  "limit_price": move["limit_price"]}
        if move["outcome"] == "refused":
            return dict(result, status="refused", reason_code=move["reason_code"], reason=REFUSALS[move["reason_code"]])
        lapse = self._lapse_code(agent_id, move["move_id"])
        if lapse is not None:
            return dict(result, status="lapsed", reason_code=lapse, reason=LAPSES[lapse])
        structure = json.loads(move["structure"])
        key = f"paper:{move['move_id']}"
        if move["kind"] == "trade":
            plan = json.loads(move["plan"])
            inquiry_id = self.store.create_inquiry(agent_id, f"Paper trade {move['symbol']}", operation_key=f"{key}:inquiry")
            proposal_id = self.store.create_proposal(
                inquiry_id, agent_id, structure, thesis=move["reason"], horizon=plan["by"],
                uncertainty=f"Wrong if: {plan['wrong_if']} Target: {plan['target']}", operation_key=f"{key}:proposal")
        else:
            proposal_id = self.store.create_proposal(move["inquiry_id"], agent_id, structure, thesis=move["reason"],
                                                     operation_key=f"{key}:proposal")
        self.store.approve_by_rules(proposal_id, agent_id, RULES_NOTE)
        order = RulesLifecycle(self.store, self.broker, agent_id=agent_id).submit(proposal_id)
        status = order["status"] if order["sync_state"] == "ok" and order["status"] in TERMINAL else "pending"
        return dict(result, status=status, order_id=order["order_id"], filled_qty=order["filled_qty"])

    def _act(self, agent_id, move, created, now):
        """Every accepted move, new or repeated, goes out under the same rules: the switch, the
        quote's age and the expiry are read again just before the order is prepared."""
        return self._resume(agent_id, move, now)

    def _lapse_code(self, agent_id, move_id):
        with self._connection() as conn:
            _ensure_schema(conn)
            row = conn.execute("SELECT reason_code FROM paper_lapses WHERE agent_id=? AND move_id=? LIMIT 1",
                               (agent_id, move_id)).fetchone()
        return None if row is None else row["reason_code"]

    def _late(self, agent_id, move, now):
        """Why an accepted move may no longer be sent now, or None while it still may."""
        if move["kind"] == "trade" and not self._switched_on(agent_id):
            return "trading_off"
        if now.astimezone(EASTERN).date() > _occ(move["symbol"])[1]:
            return "expired"
        quoted = _quote_time(json.loads(move["view"])["contract"].get("quote_time"))
        if quoted is None or not 0 <= (now - quoted).total_seconds() <= STALE_QUOTE_SECONDS:
            return "quote_stale"
        return None

    def _resume(self, agent_id, move, now):
        """Continue an accepted move after a stop.

        An order the venue has confirmed is only looked up and applied. An order
        the venue has never seen is sent only if the switch is still on, its quote
        is still fresh and the contract has not expired; otherwise the move lapses
        and its cash is released. A lapsed move is never sent."""
        if move["outcome"] != "accepted" or self._lapse_code(agent_id, move["move_id"]) is not None:
            return self._carry_out(agent_id, move)
        with self._connection() as conn:
            proposal_id = self._result_id(conn, agent_id, f"paper:{move['move_id']}:proposal")
            order = None if proposal_id is None else conn.execute(
                "SELECT order_id,inquiry_id,client_order_id,broker_revision,status FROM lineage_orders "
                "WHERE proposal_id=? LIMIT 1", (proposal_id,)).fetchone()
            order = None if order is None else dict(order)
        if order is not None and (order["broker_revision"] > 0 or order["status"] in TERMINAL):
            return self._carry_out(agent_id, move)
        if order is not None and self.broker.lookup_order(order["client_order_id"]) is not None:
            return self._carry_out(agent_id, move)  # The venue has it: apply, never resend.
        code = self._late(agent_id, move, now)
        if code is None:
            return self._carry_out(agent_id, move)
        with self._connection() as conn:
            _ensure_schema(conn)
            stamp = _now()
            conn.execute("INSERT OR IGNORE INTO paper_lapses (agent_id,move_id,reason_code,created_at) VALUES (?,?,?,?)",
                         (agent_id, move["move_id"], code, stamp))
            if order is not None:
                # The venue authoritatively has no such order and it will never be sent: release its hold.
                changed = conn.execute(
                    "UPDATE lineage_orders SET status='canceled',sync_state='ok',updated_at=? WHERE order_id=? AND agent_id=? "
                    "AND broker_revision=0 AND broker_order_id IS NULL AND status NOT IN ('filled','rejected','canceled')",
                    (stamp, order["order_id"], agent_id)).rowcount
                if changed:
                    _event(conn, order["inquiry_id"], agent_id, "order_lapsed",
                           {"order_id": order["order_id"], "reason": code}, stamp)
        return self._carry_out(agent_id, move)

    def reconcile(self, agent_id, *, now):
        """Resume every accepted move whose order is not yet final. Never places a second order."""
        now = _aware(now, "now")
        self.store._agent(agent_id)
        with self._connection() as conn:
            _ensure_schema(conn)
            lapsed = {row["move_id"] for row in conn.execute("SELECT move_id FROM paper_lapses WHERE agent_id=?", (agent_id,))}
            moves = [dict(row) for row in conn.execute(
                "SELECT * FROM paper_moves WHERE agent_id=? AND outcome='accepted' ORDER BY created_at, move_id", (agent_id,))
                if row["move_id"] not in lapsed]
            waiting = []
            for move in moves:
                proposal_id = self._result_id(conn, agent_id, f"paper:{move['move_id']}:proposal")
                order = None if proposal_id is None else conn.execute(
                    "SELECT status,sync_state FROM lineage_orders WHERE proposal_id=? LIMIT 1", (proposal_id,)).fetchone()
                if order is None or order["status"] not in TERMINAL or order["sync_state"] != "ok":
                    waiting.append(move)
        results = []
        for move in waiting:
            try:
                results.append(self._resume(agent_id, move, now))
            except (LineageError, BrokerUnavailable):
                results.append({"move_id": move["move_id"], "kind": move["kind"], "symbol": move["symbol"],
                                "qty": move["qty"], "limit_price": move["limit_price"], "status": "pending"})
        return results

    def settle_expiry(self, agent_id, symbol, underlying_close, *, close_date, now):
        """Settle a held contract after its expiry day at intrinsic value from the underlying's close.

        ``close_date`` is the trading day the close belongs to; it must be the expiry day.

        Returns the settlement (the same one on a repeat), or None when nothing is held."""
        now = _aware(now, "now")
        self.store._agent(agent_id)
        _, expiry, option_type, strike = _occ(symbol)
        close = _decimal(underlying_close)
        if close is None or close <= 0:
            raise LineageError("the underlying close must be a positive number")
        if now.astimezone(EASTERN).date() <= expiry:
            raise LineageError("the contract has not expired yet")
        if (close_date.isoformat() if isinstance(close_date, date) else close_date) != expiry.isoformat():
            raise LineageError("the close must be from the expiry day")
        with self._connection() as conn:
            _, held, closing, entries = self._ledger(conn, agent_id)
            done = conn.execute("SELECT * FROM paper_settlements WHERE agent_id=? AND symbol=? LIMIT 1",
                                (agent_id, symbol)).fetchone()
            if done is not None:
                return dict(done)
            qty = held.get(symbol, 0)
            if qty <= 0:
                return None
            if closing.get(symbol, 0):
                raise LineageConflict("a close for this contract is still in progress")
            position = conn.execute("SELECT * FROM lineage_positions WHERE agent_id=? AND symbol=? LIMIT 1",
                                    (agent_id, symbol)).fetchone()
            if position is None or position["qty"] != qty or position["average_entry_price"] is None:
                raise LineageConflict("the position does not match this desk's fills")
            with localcontext() as context:
                context.prec = 60
                intrinsic = max(Decimal(0), close - strike if option_type == "call" else strike - close)
                value = intrinsic * MULTIPLIER * qty
                realized = (Decimal(position["gross_realized_pnl"])
                            + (intrinsic - Decimal(position["average_entry_price"])) * qty * MULTIPLIER)
            stamp = _now()
            row = {"agent_id": agent_id, "symbol": symbol, "position_id": position["position_id"],
                   "expiry": expiry.isoformat(), "close_date": expiry.isoformat(), "qty": qty, "underlying_close": _text_out(close),
                   "intrinsic": _text_out(intrinsic), "value": _text_out(value),
                   "realized_pnl": _text_out((intrinsic - Decimal(position["average_entry_price"])) * qty * MULTIPLIER),
                   "label": SETTLEMENT_LABEL, "settled_at": stamp}
            conn.execute(f"INSERT INTO paper_settlements ({','.join(row)}) VALUES ({','.join('?' * len(row))})",
                         tuple(row.values()))
            conn.execute("UPDATE lineage_positions SET qty=0,average_entry_price=NULL,cost_basis='0',gross_realized_pnl=?,"
                         "status='closed',updated_at=? WHERE position_id=? AND agent_id=?",
                         (_text_out(realized), stamp, position["position_id"], agent_id))
            inquiry_id = self._result_id(conn, agent_id, f"paper:{entries[symbol]['move_id']}:inquiry")
            if inquiry_id is not None:
                _event(conn, inquiry_id, agent_id, "position_settled",
                       {"position_id": position["position_id"], "symbol": symbol, "qty": qty,
                        "intrinsic": row["intrinsic"], "underlying_close": row["underlying_close"],
                        "authority": "simulated_expiry"}, stamp)
            return row
