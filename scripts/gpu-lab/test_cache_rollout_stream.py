import unittest,tempfile
from pathlib import Path
from cache_canary import route,gate
from cache_request_dedupe import Ledger
from cache_model_lifecycle import transition
from cache_stream_control import Stream
class Tests(unittest.TestCase):
    def test_route(self):
        self.assertEqual(route("t","r",0),"stable");self.assertEqual(route("t","r",100),"canary")
    def test_gate(self):
        self.assertEqual(gate(dict(samples=100,error_rate=0,p95=1),dict(samples=100,error_rate=.1,p95=1)),"rollback")
    def test_dedupe(self):
        with tempfile.TemporaryDirectory() as d:
            l=Ledger(str(Path(d)/"db"));self.assertEqual(l.claim("t","r",b"a",1),"new");self.assertEqual(l.claim("t","r",b"a",2),"duplicate");self.assertEqual(l.claim("t","r",b"b",2),"conflict")
    def test_lifecycle(self):
        self.assertFalse(transition("loading","ready"));self.assertTrue(transition("loading","ready",verified=True))
    def test_stream(self):
        s=Stream(3);self.assertTrue(s.accept(b"abc"));self.assertFalse(s.accept(b"d"));self.assertTrue(s.cancelled.is_set())
