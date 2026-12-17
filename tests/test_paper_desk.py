"""The trading desk, offline: docs/specs/PAPER_TRADING.md phase 1. No network, no agent wiring."""
from datetime import datetime, timedelta, timezone
from decimal import Decimal
import json
from pathlib import Path
import socket
import sqlite3
import tempfile
import unittest
from unittest import mock

from core.trading.broker import FILL_LABEL, Broker, BrokerUnavailable, PracticeBroker
from core.trading.lifecycle import RulesLifecycle
from core.trading.lineage.errors import LineageAccessError, LineageConflict, LineageError
from core.trading.lineage.store import LineageStore
from core.trading.mock_broker import MockBroker
from core.trading.paper import RULES_NOTE, STALE_QUOTE_SECONDS, STARTING_CASH, PaperDesk

NOW = datetime(2027, 1, 5, 15, 0, tzinfo=timezone.utc)  # Tuesday, 10:00 in New York
CALL = "SPY270115C00600000"
PUT = "SPY270115P00590000"


def contract(symbol=CALL, *, bid=4.9, ask=5.1, quoted=NOW - timedelta(minutes=5)):
    kind = "call" if symbol[9] == "C" else "put"
    item = {"symbol": symbol, "type": kind, "strike": int(symbol[-8:]) / 1000, "expiration": "2027-01-15",
            "bid": bid, "ask": ask, "stale": False}
    if quoted is not None:
        item["quote_time"] = quoted.isoformat()
    return item


def view(*contracts, status="open"):
    return {"status": status, "symbol": "SPY", "feed": "indicative", "source": "alpaca-options",
            "checked_at": NOW.isoformat(), "contracts": list(contracts) or [contract(), contract(PUT, bid=3.0, ask=3.2)]}


def trade(contracts=1, *, strike=600, option_type="call", **changes):
    choice = {"underlying": "SPY", "expiry": "2027-01-15", "option_type": option_type, "strike": strike,
              "contracts": contracts, "reason": "Breakout above the range",
              "plan": {"wrong_if": "SPY closes under 590", "target": "Sell at double", "by": "2027-01-14"}}
    choice.update(changes)
    return choice


class PaperDeskTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name) / "trade_queue.sqlite3"
        self.venue = Path(folder.name) / "practice.sqlite3"
        network = mock.patch.object(socket, "socket", side_effect=AssertionError("network forbidden"))
        network.start()
        self.addCleanup(network.stop)
        self.switch = {"alchemist": True, "oracle": True}
        self.store = LineageStore(self.path)
        self.broker = PracticeBroker(self.venue)
        self.desk = PaperDesk(self.store, self.broker, enabled=lambda agent: self.switch.get(agent, False))

    def count(self, sql, *, venue=False):
        with sqlite3.connect(self.venue if venue else self.path) as conn:
            return conn.execute(sql).fetchone()[0]

    def cash(self, agent="alchemist"):
        return Decimal(self.desk.account(agent)["cash"])

    def open(self, contracts=2, move="m1", agent="alchemist", **kwargs):
        return self.desk.open_trade(agent, move, trade(contracts, **kwargs), view(), now=NOW)

    # -- the doorway and the switch ------------------------------------------

    def test_stale_limit_is_the_options_view_limit(self):
        from core.market.options import STALE_QUOTE_SECONDS as VIEW_LIMIT
        self.assertEqual(STALE_QUOTE_SECONDS, VIEW_LIMIT)

    def test_only_a_paper_broker_is_accepted(self):
        self.assertIsInstance(self.broker, Broker)
        with self.assertRaises(LineageAccessError):
            PaperDesk(self.store, MockBroker(Path(self.venue.parent) / "plain.sqlite3"), enabled=lambda agent: True)
        with self.assertRaises(LineageAccessError):
            PaperDesk(self.store, object(), enabled=lambda agent: True)

    def test_switch_off_or_unreadable_refuses_without_any_order(self):
        self.switch["alchemist"] = False
        result = self.open(move="off")
        self.assertEqual((result["status"], result["reason_code"]), ("refused", "trading_off"))
        broken = PaperDesk(self.store, self.broker, enabled=lambda agent: 1 / 0)
        self.assertEqual(broken.open_trade("alchemist", "err", trade(), view(), now=NOW)["reason_code"], "trading_off")
        truthy = PaperDesk(self.store, self.broker, enabled=lambda agent: "yes")
        self.assertEqual(truthy.open_trade("alchemist", "str", trade(), view(), now=NOW)["reason_code"], "trading_off")
        self.assertEqual(self.count("SELECT COUNT(*) FROM mock_venue_orders", venue=True), 0)
        self.assertEqual(self.count("SELECT COUNT(*) FROM trade_queue"), 0)
        self.assertEqual([r["reason"] for r in self.desk.refusals("alchemist")], ["trading is switched off"] * 3)

    # -- opening -------------------------------------------------------------

    def test_trade_fills_at_the_ask_and_costs_one_hundred_times_the_quote(self):
        result = self.open(2)
        self.assertEqual((result["status"], result["symbol"], result["limit_price"], result["filled_qty"]),
                         ("filled", CALL, "5.1", 2))
        self.assertEqual(self.cash(), STARTING_CASH - Decimal("1020"))
        account = self.desk.account("alchemist")
        self.assertEqual(len(account["positions"]), 1)
        position = account["positions"][0]
        self.assertEqual((position["symbol"], position["contracts"], position["average_entry_price"]), (CALL, 2, "5.1"))
        self.assertEqual(position["plan"]["wrong_if"], "SPY closes under 590")
        # One queue row, approved by the rules and not by a person.
        with sqlite3.connect(self.path) as conn:
            status, notes = conn.execute("SELECT status, reviewer_notes FROM trade_queue").fetchone()
            events = [json.loads(p) for (p,) in conn.execute(
                "SELECT payload FROM lineage_events WHERE kind='proposal_reviewed'")]
            kept = json.loads(conn.execute("SELECT view FROM paper_moves").fetchone()[0])
        self.assertEqual((status, notes), ("approved", RULES_NOTE))
        self.assertEqual([e["source"] for e in events], ["trading_rules"])
        self.assertEqual((kept["contract"]["ask"], kept["label"]), ("5.1", FILL_LABEL))
        self.assertEqual(len(kept["view"]["contracts"]), 2)
        self.assertEqual(self.broker.positions(), {CALL: 2})
        self.assertEqual(self.broker.list_fills()[0]["label"], FILL_LABEL)

    def test_cash_is_the_only_limit(self):
        # 20 contracts at 5.10 cost $10,200: more than the $10,000 account.
        refused = self.open(20, move="big")
        self.assertEqual((refused["status"], refused["reason_code"]), ("refused", "not_enough_cash"))
        self.assertEqual(self.open(19, move="fits")["status"], "filled")
        self.assertEqual(self.cash(), Decimal("310"))
        self.assertEqual(self.open(1, move="one-more")["reason_code"], "not_enough_cash")
        # Other agents have their own $10,000.
        self.assertEqual(self.open(19, move="fits", agent="oracle")["status"], "filled")

    def test_quote_checks(self):
        cases = {
            "not_on_view": view(contract(PUT)),
            "quote_stale": view(contract(quoted=NOW - timedelta(seconds=STALE_QUOTE_SECONDS + 1))),
            "market_closed": view(contract(), status="closed"),
            "no_quote": view(contract(ask=0)),
        }
        for code, options in cases.items():
            with self.subTest(code=code):
                result = self.desk.open_trade("alchemist", code, trade(), options, now=NOW)
                self.assertEqual(result["reason_code"], code)
        for move, options in (("future", view(contract(quoted=NOW + timedelta(seconds=1)))),
                              ("no-time", view(contract(quoted=None)))):
            self.assertEqual(self.desk.open_trade("alchemist", move, trade(), options, now=NOW)["reason_code"],
                             "quote_stale")
        other = dict(view(), symbol="QQQ")
        self.assertEqual(self.desk.open_trade("alchemist", "qqq", trade(), other, now=NOW)["reason_code"], "not_on_view")
        self.assertEqual(self.open(1, move="edge")["status"], "filled")
        self.assertEqual(self.count("SELECT COUNT(*) FROM mock_venue_orders", venue=True), 1)

    def test_invalid_choices_are_refused_not_raised(self):
        bad = [trade(0), trade(True), trade(1, strike=600.0001), trade(1, option_type="straddle"),
               trade(1, plan={"target": "x"}), trade(1, reason=""), trade(1, reason="x" * 301), "trade",
               trade(1, underlying="spy"), trade(1, expiry="soon")]
        for index, choice in enumerate(bad):
            with self.subTest(index=index):
                result = self.desk.open_trade("alchemist", f"bad-{index}", choice, view(), now=NOW)
                self.assertEqual(result["reason_code"], "invalid_choice")
        with self.assertRaises(LineageError):
            self.desk.open_trade("alchemist", "naive", trade(), view(), now=NOW.replace(tzinfo=None))

    # -- never twice -----------------------------------------------------------

    def test_one_move_one_order_even_when_the_quote_moves(self):
        first = self.open(2, move="same")
        moved = view(contract(ask=9.9))
        again = self.desk.open_trade("alchemist", "same", trade(2), moved, now=NOW + timedelta(hours=3))
        self.assertEqual((again["status"], again["order_id"], again["limit_price"]),
                         ("filled", first["order_id"], "5.1"))
        self.assertEqual(self.count("SELECT COUNT(*) FROM mock_venue_orders", venue=True), 1)
        self.assertEqual(self.cash(), STARTING_CASH - Decimal("1020"))
        with self.assertRaises(LineageConflict):
            self.desk.close_trade("alchemist", "same", {"symbol": CALL, "reason": "done"}, view(), now=NOW)

    def test_lost_acknowledgement_reserves_cash_then_reconciles_without_a_second_order(self):
        self.broker.fail_after_accept_once = True
        pending = self.open(2, move="lost")
        self.assertEqual(pending["status"], "pending")
        # The unconfirmed order keeps its cost set aside.
        self.assertEqual(self.cash(), STARTING_CASH - Decimal("1020"))
        self.assertEqual(self.open(18, move="too-much")["reason_code"], "not_enough_cash")
        [done] = self.desk.reconcile("alchemist", now=NOW)
        self.assertEqual((done["move_id"], done["status"]), ("lost", "filled"))
        self.assertEqual(self.desk.reconcile("alchemist", now=NOW), [])
        self.assertEqual(self.count("SELECT COUNT(*) FROM mock_venue_orders", venue=True), 1)
        self.assertEqual(self.cash(), STARTING_CASH - Decimal("1020"))

    def test_venue_rejection_releases_the_cash(self):
        self.broker.reject_next = True
        self.assertEqual(self.open(2, move="rejected")["status"], "rejected")
        self.assertEqual(self.cash(), STARTING_CASH)
        self.assertEqual(self.desk.account("alchemist")["positions"], [])

    # -- closing ---------------------------------------------------------------

    def test_close_sells_at_the_bid_and_books_the_gain(self):
        self.open(2)
        later = NOW + timedelta(days=1)
        closed = self.desk.close_trade("alchemist", "c1", {"symbol": CALL, "reason": "Target reached"},
                                       view(contract(bid=6.0, ask=6.2, quoted=later)), now=later)
        self.assertEqual((closed["status"], closed["qty"], closed["limit_price"]), ("filled", 2, "6"))
        account = self.desk.account("alchemist")
        self.assertEqual(Decimal(account["cash"]), STARTING_CASH - Decimal("1020") + Decimal("1200"))
        self.assertEqual(Decimal(account["gross_realized_pnl"]), Decimal("180"))
        self.assertEqual(account["positions"], [])
        self.assertEqual(self.broker.positions(), {})

    def test_partial_close_then_the_rest(self):
        self.open(3)
        one = self.desk.close_trade("alchemist", "c1", {"symbol": CALL, "reason": "Trim", "contracts": 1}, view(), now=NOW)
        self.assertEqual((one["status"], one["qty"]), ("filled", 1))
        self.assertEqual(self.desk.account("alchemist")["positions"][0]["contracts"], 2)
        rest = self.desk.close_trade("alchemist", "c2", {"symbol": CALL, "reason": "Out"}, view(), now=NOW)
        self.assertEqual(rest["qty"], 2)
        self.assertEqual(self.desk.account("alchemist")["positions"], [])

    def test_close_with_no_bid_is_no_quote_not_filled(self):
        self.open(2)
        result = self.desk.close_trade("alchemist", "c1", {"symbol": CALL, "reason": "Exit"},
                                       view(contract(bid=0, ask=0.05)), now=NOW)
        self.assertEqual((result["status"], result["reason"]), ("refused", "no quote, not filled"))
        self.assertEqual(self.desk.account("alchemist")["positions"][0]["contracts"], 2)
        missing = self.desk.close_trade("alchemist", "c2", {"symbol": CALL, "reason": "Exit"}, view(contract(PUT)), now=NOW)
        self.assertEqual(missing["reason"], "no quote, not filled")
        closed = self.desk.close_trade("alchemist", "c3", {"symbol": CALL, "reason": "Exit"}, view(status="closed"), now=NOW)
        self.assertEqual(closed["reason_code"], "no_quote")

    def test_only_the_owner_can_close_and_only_what_it_holds(self):
        self.open(2)
        theirs = self.desk.close_trade("oracle", "c1", {"symbol": CALL, "reason": "Not mine"}, view(), now=NOW)
        self.assertEqual(theirs["reason_code"], "not_held")
        self.assertEqual(self.desk.close_trade("alchemist", "c2", {"symbol": PUT, "reason": "None"}, view(),
                                               now=NOW)["reason_code"], "not_held")
        self.assertEqual(self.desk.close_trade("alchemist", "c3", {"symbol": CALL, "reason": "Too many", "contracts": 3},
                                               view(), now=NOW)["reason_code"], "invalid_choice")
        self.assertEqual(self.desk.close_trade("alchemist", "c4", {"symbol": "nonsense", "reason": "x"}, view(),
                                               now=NOW)["reason_code"], "invalid_choice")
        proposal = self.store.create_proposal(
            self.store.create_inquiry("oracle", "Other", operation_key="i"), "oracle",
            json.loads(self.count("SELECT structure FROM paper_moves LIMIT 1")), operation_key="p")
        with self.assertRaises(LineageAccessError):
            RulesLifecycle(self.store, self.broker, agent_id="alchemist").submit(proposal)

    def test_switch_off_stops_new_trades_but_never_closes(self):
        self.open(2)
        self.broker.fail_after_accept_once = True
        pending = self.desk.close_trade("alchemist", "c1", {"symbol": CALL, "reason": "Trim", "contracts": 1}, view(), now=NOW)
        self.assertEqual(pending["status"], "pending")
        self.switch["alchemist"] = False
        self.assertEqual(self.open(1, move="new")["reason_code"], "trading_off")
        [resumed] = self.desk.reconcile("alchemist", now=NOW)
        self.assertEqual((resumed["move_id"], resumed["status"]), ("c1", "filled"))
        closed = self.desk.close_trade("alchemist", "c2", {"symbol": CALL, "reason": "Out"}, view(), now=NOW)
        self.assertEqual((closed["status"], closed["qty"]), ("filled", 1))
        self.assertEqual(self.desk.account("alchemist")["positions"], [])
        # Closes still need market hours and a real quote.
        self.switch["alchemist"] = True
        self.open(1, move="again")
        self.switch["alchemist"] = False
        shut = self.desk.close_trade("alchemist", "c3", {"symbol": CALL, "reason": "Out"}, view(status="closed"), now=NOW)
        self.assertEqual(shut["reason"], "no quote, not filled")

    def test_switch_turned_off_after_the_decision_stops_the_order(self):
        answers = iter([True, False])
        flipping = PaperDesk(self.store, self.broker, enabled=lambda agent: next(answers, False))
        result = flipping.open_trade("alchemist", "flip", trade(1), view(), now=NOW)
        self.assertEqual((result["status"], result["reason_code"]), ("lapsed", "trading_off"))
        self.assertEqual(self.count("SELECT COUNT(*) FROM mock_venue_orders", venue=True), 0)
        self.assertEqual(self.cash(), STARTING_CASH)

    def test_an_expired_contract_cannot_be_bought(self):
        after = datetime(2027, 1, 16, 15, 0, tzinfo=timezone.utc)
        result = self.desk.open_trade("alchemist", "old", trade(1), view(contract(quoted=after)), now=after)
        self.assertEqual(result["reason_code"], "expired")
        self.assertEqual(self.count("SELECT COUNT(*) FROM mock_venue_orders", venue=True), 0)

    def test_rules_approval_is_only_for_the_desks_own_proposals(self):
        self.open(1)
        structure = json.loads(self.count("SELECT structure FROM paper_moves LIMIT 1"))
        inquiry = self.store.create_inquiry("alchemist", "Outside the desk", operation_key="outside-i")
        outside = self.store.create_proposal(inquiry, "alchemist", structure, operation_key="outside-p")
        with self.assertRaises(LineageAccessError):
            self.store.approve_by_rules(outside, "alchemist", RULES_NOTE)
        self.assertEqual(self.store.get_proposal(outside, "alchemist")["review_status"], "pending")

    def test_venue_positions_leave_out_anything_not_held(self):
        structure = json.loads(json.dumps({
            "symbol": PUT, "underlying": "SPY", "expiry": "2027-01-15", "option_type": "put", "strike": "590",
            "side": "sell", "intent": "close", "qty": 1, "order_type": "limit", "limit_price": "3",
            "multiplier": 100}))
        self.broker.submit_order("direct-sell", structure)
        self.assertEqual(self.broker.positions(), {})

    def test_venue_fills_list_oldest_first_even_at_the_same_moment(self):
        structure = {"symbol": CALL, "underlying": "SPY", "expiry": "2027-01-15", "option_type": "call",
                     "strike": "600", "side": "buy", "intent": "open", "qty": 1, "order_type": "limit",
                     "limit_price": "5.1", "multiplier": 100}
        with mock.patch("core.trading.broker._timestamp", return_value="2027-01-05T15:00:00.000000Z"):
            for index in range(20):
                self.broker.submit_order(f"same-{index:02d}", structure)
        self.assertEqual([fill["client_order_id"] for fill in self.broker.list_fills()],
                         [f"same-{index:02d}" for index in range(20)])

    def test_held_symbols_lists_every_agents_open_contracts(self):
        self.assertEqual(self.desk.held_symbols(), [])
        self.open(2)
        self.desk.open_trade("oracle", "s1", trade(1, option_type="put", strike=590), view(), now=NOW)
        self.assertEqual(self.desk.held_symbols(), [CALL, PUT])
        self.desk.close_trade("alchemist", "c1", {"symbol": CALL, "reason": "Done."}, view(), now=NOW)
        self.assertEqual(self.desk.held_symbols(), [PUT])
        self.open(2, move="m2")
        self.desk.close_trade("alchemist", "c2", {"symbol": CALL, "reason": "Half.", "contracts": 1}, view(), now=NOW)
        self.assertEqual(self.desk.held_symbols(), [CALL, PUT])  # One contract still held.
        self.desk.settle_expiry("oracle", PUT, 600, close_date="2027-01-15",
                                now=datetime(2027, 1, 16, 15, 0, tzinfo=timezone.utc))
        self.assertEqual(self.desk.held_symbols(), [CALL])  # Settled at expiry: no longer held.

    def test_held_symbols_does_not_rebuild_every_ledger(self):
        self.open(1)
        self.desk.open_trade("oracle", "s1", trade(1, option_type="put", strike=590), view(), now=NOW)
        with mock.patch.object(PaperDesk, "_ledger", side_effect=AssertionError("ledger rebuilt per agent")):
            self.assertEqual(self.desk.held_symbols(), [CALL, PUT])

    def test_invalid_quote_collections_are_refused(self):
        for key in ("held", "contracts"):
            result = PaperDesk._quoted({"status": "open", key: True}, CALL, NOW, price_key="bid")
            self.assertEqual(result, (None, "not_on_view"))

    def test_a_held_contract_quoted_by_symbol_can_be_closed(self):
        self.open(1)
        held_only = {"status": "open", "symbol": "SPY", "contracts": [], "held": [contract(bid=6.0, ask=6.2)]}
        result = self.desk.close_trade("alchemist", "c-held", {"symbol": CALL, "reason": "Target hit."}, held_only, now=NOW)
        self.assertEqual(result["status"], "filled")
        self.assertEqual(self.desk.held_symbols(), [])

    def test_close_in_progress_blocks_a_second_close(self):
        self.open(2)
        self.broker.fail_after_accept_once = True
        self.assertEqual(self.desk.close_trade("alchemist", "c1", {"symbol": CALL, "reason": "Out"}, view(),
                                               now=NOW)["status"], "pending")
        self.assertEqual(self.desk.close_trade("alchemist", "c2", {"symbol": CALL, "reason": "Again"}, view(),
                                               now=NOW)["reason_code"], "close_pending")
        self.desk.reconcile("alchemist", now=NOW)
        self.assertEqual(self.count("SELECT COUNT(*) FROM mock_venue_orders", venue=True), 2)
        self.assertEqual(self.desk.account("alchemist")["positions"], [])

    # -- stops and retries -------------------------------------------------------

    def test_a_stop_at_any_step_resumes_to_one_order(self):
        steps = [(self.store, "create_inquiry"), (self.store, "create_proposal"), (self.store, "approve_by_rules"),
                 (RulesLifecycle, "submit")]
        for index, (owner, name) in enumerate(steps):
            with self.subTest(step=name):
                move = f"stop-{index}"
                original = getattr(owner, name)
                calls = {"n": 0}

                def once(*args, **kwargs):
                    calls["n"] += 1
                    if calls["n"] == 1:
                        raise RuntimeError("stopped")
                    return original(*args, **kwargs)

                with mock.patch.object(owner, name, side_effect=once, autospec=owner is RulesLifecycle):
                    with self.assertRaises(RuntimeError):
                        self.desk.open_trade("alchemist", move, trade(1), view(), now=NOW)
                    before = self.cash()
                    # The cost stays set aside while the move is unfinished.
                    self.assertEqual(before, STARTING_CASH - Decimal("510") * (index + 1))
                    result = self.desk.open_trade("alchemist", move, trade(1), view(contract(ask=7.7)),
                                                  now=NOW + timedelta(minutes=1))
                self.assertEqual((result["status"], result["limit_price"]), ("filled", "5.1"))
                self.assertEqual(self.cash(), before)
        self.assertEqual(self.count("SELECT COUNT(*) FROM mock_venue_orders", venue=True), 4)

    def test_an_unsent_move_lapses_instead_of_going_out_late(self):
        cases = {"trading_off": NOW, "quote_stale": NOW + timedelta(hours=2),
                 "expired": datetime(2027, 1, 16, 15, 0, tzinfo=timezone.utc)}
        for code, later in cases.items():
            with self.subTest(code=code):
                move = f"lapse-{code}"
                with mock.patch.object(self.broker, "submit_order", side_effect=BrokerUnavailable("down")):
                    pending = self.desk.open_trade("alchemist", move, trade(1), view(), now=NOW)
                self.assertEqual(pending["status"], "pending")
                self.switch["alchemist"] = code != "trading_off"
                [result] = self.desk.reconcile("alchemist", now=later)
                self.assertEqual((result["move_id"], result["status"], result["reason_code"]), (move, "lapsed", code))
                self.switch["alchemist"] = True
                again = self.desk.open_trade("alchemist", move, trade(1), view(), now=NOW)
                self.assertEqual(again["status"], "lapsed")
                self.assertEqual(self.desk.reconcile("alchemist", now=NOW), [])
        self.assertEqual(self.cash(), STARTING_CASH)
        self.assertEqual(self.count("SELECT COUNT(*) FROM mock_venue_orders", venue=True), 0)
        with sqlite3.connect(self.path) as conn:
            statuses = [s for (s,) in conn.execute("SELECT status FROM lineage_orders")]
        self.assertEqual(statuses, ["canceled"] * 3)

    def test_a_confirmed_order_is_applied_even_when_late(self):
        self.broker.fail_after_accept_once = True
        self.assertEqual(self.open(1, move="late")["status"], "pending")
        self.switch["alchemist"] = False
        [result] = self.desk.reconcile("alchemist", now=NOW + timedelta(days=30))
        self.assertEqual(result["status"], "filled")

    # -- position shapes -----------------------------------------------------------

    def test_two_buys_then_one_close_and_a_reopen(self):
        self.open(1, move="b1")
        self.desk.open_trade("alchemist", "b2", trade(2, plan={"wrong_if": "Under 580", "target": "Hold", "by": "2027-01-13"}),
                             view(contract(ask=6.0)), now=NOW)
        position = self.desk.account("alchemist")["positions"][0]
        self.assertEqual((position["contracts"], position["plan"]["wrong_if"]), (3, "Under 580"))
        self.assertEqual(Decimal(position["average_entry_price"]), (Decimal("5.1") + Decimal("12")) / 3)
        closed = self.desk.close_trade("alchemist", "c1", {"symbol": CALL, "reason": "Out"}, view(), now=NOW)
        self.assertEqual((closed["status"], closed["qty"]), ("filled", 3))
        self.assertEqual(self.cash(), STARTING_CASH - Decimal("510") - Decimal("1200") + Decimal("1470"))
        reopened = self.open(1, move="b3")
        self.assertEqual(reopened["status"], "filled")
        position = self.desk.account("alchemist")["positions"][0]
        self.assertEqual((position["contracts"], position["average_entry_price"]), (1, "5.1"))

    # -- expiry ----------------------------------------------------------------

    def test_expiry_settles_in_the_money_at_simulated_intrinsic_value(self):
        self.open(2)
        after = datetime(2027, 1, 16, 15, 0, tzinfo=timezone.utc)
        with self.assertRaises(LineageError):
            self.desk.settle_expiry("alchemist", CALL, 612, close_date="2027-01-15", now=datetime(2027, 1, 15, 20, 0, tzinfo=timezone.utc))
        self.assertEqual(self.desk.close_trade("alchemist", "late", {"symbol": CALL, "reason": "Too late"}, view(),
                                               now=after)["reason_code"], "expired")
        with self.assertRaises(LineageError):
            self.desk.settle_expiry("alchemist", CALL, "612", close_date="2027-01-14", now=after)
        settled = self.desk.settle_expiry("alchemist", CALL, "612", close_date="2027-01-15", now=after)
        self.assertEqual((settled["intrinsic"], settled["value"], settled["realized_pnl"]), ("12", "2400", "1380"))
        self.assertIn("simulated", settled["label"])
        self.assertEqual(self.desk.settle_expiry("alchemist", CALL, "650", close_date="2027-01-15", now=after)["value"], "2400")
        account = self.desk.account("alchemist")
        self.assertEqual(Decimal(account["cash"]), STARTING_CASH - Decimal("1020") + Decimal("2400"))
        self.assertEqual(Decimal(account["gross_realized_pnl"]), Decimal("1380"))
        self.assertEqual(account["positions"], [])

    def test_worthless_expiry_settles_at_zero(self):
        self.desk.open_trade("alchemist", "p1", trade(1, strike=590, option_type="put"), view(), now=NOW)
        after = datetime(2027, 1, 18, 15, 0, tzinfo=timezone.utc)
        settled = self.desk.settle_expiry("alchemist", PUT, 600.25, close_date="2027-01-15", now=after)
        self.assertEqual((settled["value"], settled["realized_pnl"]), ("0", "-320"))
        self.assertEqual(self.cash(), STARTING_CASH - Decimal("320"))
        self.assertIsNone(self.desk.settle_expiry("oracle", PUT, 600, close_date="2027-01-15", now=after))

    def test_history_is_append_only(self):
        self.open(1)
        self.desk.settle_expiry("alchemist", CALL, 590, close_date="2027-01-15", now=datetime(2027, 1, 16, 15, 0, tzinfo=timezone.utc))
        with sqlite3.connect(self.path) as conn:
            for statement in ("UPDATE paper_moves SET reason='x'", "DELETE FROM paper_moves",
                              "UPDATE paper_settlements SET value='1'", "DELETE FROM paper_settlements"):
                with self.subTest(statement=statement), self.assertRaises(sqlite3.IntegrityError):
                    conn.execute(statement)


if __name__ == "__main__":
    unittest.main()
