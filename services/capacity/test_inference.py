import tempfile
import unittest
from pathlib import Path
from capacity import Capacity
from inference import InferenceLedger

class LedgerTest(unittest.TestCase):
    def test_idempotency_and_window(self):
        with tempfile.TemporaryDirectory() as d:
            store=Capacity(Path(d)/'db'); store.register_tenant('a',1000,1000); store.register_tenant('b',1000,1000)
            ledger=InferenceLedger(store)
            event=('a','req1','model',10,100,50,2,4)
            ledger.record(*event); ledger.record(*event)
            with self.assertRaises(ValueError): ledger.record(*event[:-1],5)
            self.assertEqual(ledger.statement('a',10,11)['total_nanocurrency'],400)
            self.assertEqual(ledger.statement('a',0,10)['total_nanocurrency'],0)
            self.assertEqual(ledger.statement('b',0,20)['total_nanocurrency'],0)
