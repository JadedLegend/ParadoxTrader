"""Regression coverage for independent review findings; no app import."""
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest import mock

from core.trading.lineage import LineageStore
from core.trading.lineage.errors import LineageAccessError
from core.trading.lifecycle import PaperLifecycle
from core.trading.mock_broker import MockBroker
from core.trading.queue import TradeQueue
from scripts.build_lineage_fixture import STRUCTURE



class LineageBoundaries(unittest.TestCase):
    def setUp(self):
        for target in ('socket.create_connection', 'socket.socket.connect', 'urllib.request.urlopen'):
            guard = self.enterContext(mock.patch(target, side_effect=AssertionError('network forbidden')))
            self.addCleanup(guard.assert_not_called)

    def test_other_valid_options_contracts_are_not_pilot_execution_authority(self):
        candidates = [
            {**STRUCTURE, 'symbol': 'AAPL270115C00100000', 'underlying': 'AAPL'},
            {**STRUCTURE, 'symbol': 'DEMO270115P00100000', 'option_type': 'put'},
        ]
        for index, structure in enumerate(candidates):
            with self.subTest(symbol=structure['symbol']), TemporaryDirectory() as folder:
                store = LineageStore(Path(folder) / 'trade_queue.sqlite3')
                inquiry = store.create_inquiry('alchemist', 'Optional alternative structure', operation_key='inquiry')
                proposal = store.create_proposal(inquiry, 'alchemist', structure, operation_key='proposal')
                queue = TradeQueue(store.db_path)
                self.assertTrue(queue.approve(store.get_proposal(proposal, 'alchemist')['queue_id']))
                broker = MockBroker(Path(folder) / 'mock_broker.sqlite3')
                service = PaperLifecycle(store, broker)
                with mock.patch.object(broker, 'lookup_order', wraps=broker.lookup_order) as lookup, \
                     mock.patch.object(broker, 'submit_order', wraps=broker.submit_order) as dispatch:
                    with self.assertRaises(LineageAccessError):
                        service.submit(proposal)
                    lookup.assert_not_called()
                    dispatch.assert_not_called()
                self.assertEqual(store.get_inquiry(inquiry, operator=True)['orders'], [])
                self.assertEqual(store.get_inquiry(inquiry, operator=True)['positions'], [])
