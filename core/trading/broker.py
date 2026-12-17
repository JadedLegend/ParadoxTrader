"""The broker doorway, and the practice broker behind it (docs/specs/PAPER_TRADING.md, phase 1).

Every venue offers the same four operations: submit, look up, cancel, and list
fills and positions. Only code calls the doorway; agents never see keys or
broker addresses. A venue must say it is paper (``paper = True``); the trading
desk refuses any other.

The practice broker is the local mock venue with quote-based fills. The desk
sets each limit from the quote the agent was shown (a buy at the ask, a sell
at the bid), and the practice broker fills that limit in full, in the same
transaction that accepts the order, so a stop between accepting and filling
cannot leave a half-done order. Every fill is simulated against an indicative
delayed quote, and the desk records that label beside the quote it used.
"""
from __future__ import annotations

import json
from typing import Protocol, runtime_checkable
from uuid import uuid4

from .mock_broker import (BrokerConflict, BrokerUnavailable, MockBroker, _client_id, _decimal_text, _price,
                          _structure, _timestamp)

FILL_LABEL = "simulated, indicative delayed quote"

__all__ = ["Broker", "BrokerConflict", "BrokerUnavailable", "FILL_LABEL", "PracticeBroker"]


@runtime_checkable
class Broker(Protocol):
    """The doorway every venue implements. Snapshots follow the mock venue contract."""

    paper: bool

    def submit_order(self, client_order_id, structure): ...

    def lookup_order(self, client_order_id): ...

    def cancel_order(self, client_order_id): ...

    def list_fills(self): ...

    def positions(self): ...


class PracticeBroker(MockBroker):
    """Paper venue: a limit order is accepted and filled in full at its limit price, atomically.

    The ``reject_next``, ``fail_after_accept_once`` and ``unavailable`` test flags
    behave as in MockBroker. A lost acknowledgement leaves the filled order in the
    venue, so a later lookup finds it and nothing is bought twice.
    """

    paper = True

    def submit_order(self, client_order_id, structure):
        client_order_id = _client_id(client_order_id)
        lost_ack = False
        with self._transaction() as conn:
            self._check_available(conn)
            normalized = _structure(structure)
            payload = json.dumps(normalized, sort_keys=True, separators=(",", ":"))
            row = self._row(conn, client_order_id)
            if row is not None:
                if row["structure_json"] != payload:
                    raise BrokerConflict("mock client identity already has a different request")
                return self._snapshot(conn, row)
            now = _timestamp()
            qty = normalized["qty"]
            if self._flag(conn, "reject_next"):
                conn.execute("UPDATE mock_venue_controls SET enabled = 0 WHERE name = 'reject_next'")
                conn.execute("INSERT INTO mock_venue_orders VALUES (?, ?, ?, 'rejected', 1, ?, 0, ?, ?)",
                             (client_order_id, str(uuid4()), payload, qty, now, now))
            else:
                price = _decimal_text(_price(normalized["limit_price"]))
                conn.execute("INSERT INTO mock_venue_orders VALUES (?, ?, ?, 'filled', 2, ?, ?, ?, ?)",
                             (client_order_id, str(uuid4()), payload, qty, qty, now, now))
                conn.execute("INSERT INTO mock_venue_fills VALUES (?, ?, 1, ?, ?, ?)",
                             (str(uuid4()), client_order_id, qty, price, now))
                if self._flag(conn, "fail_after_accept_once"):
                    conn.execute("UPDATE mock_venue_controls SET enabled = 0 WHERE name = 'fail_after_accept_once'")
                    lost_ack = True
            snapshot = self._snapshot(conn, self._row(conn, client_order_id))
        if lost_ack:
            raise BrokerUnavailable("practice submission acknowledgement unavailable")
        return snapshot

    def list_fills(self):
        """Every venue fill, oldest first, with its order's contract and side."""
        with self._transaction() as conn:
            self._check_available(conn)
            rows = conn.execute(
                "SELECT f.fill_id, f.client_order_id, f.qty, f.price, f.created_at, o.structure_json "
                "FROM mock_venue_fills f JOIN mock_venue_orders o ON o.client_order_id = f.client_order_id "
                "ORDER BY f.created_at, f.rowid").fetchall()  # rowid: insertion order breaks ties
        fills = []
        for row in rows:
            structure = json.loads(row["structure_json"])
            fills.append({"fill_id": row["fill_id"], "client_order_id": row["client_order_id"],
                          "symbol": structure["symbol"], "side": structure["side"], "qty": row["qty"],
                          "price": row["price"], "created_at": row["created_at"], "label": FILL_LABEL})
        return fills

    def positions(self):
        """Net long contracts per symbol from the venue's own fills; closed symbols are left out."""
        held = {}
        for fill in self.list_fills():
            held[fill["symbol"]] = held.get(fill["symbol"], 0) + (fill["qty"] if fill["side"] == "buy" else -fill["qty"])
        return {symbol: qty for symbol, qty in sorted(held.items()) if qty > 0}
