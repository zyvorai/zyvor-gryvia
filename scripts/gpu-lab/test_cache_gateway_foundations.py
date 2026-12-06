import unittest,tempfile
from pathlib import Path
from cache_model_registry import Registry
from cache_circuit import Circuit
from cache_sse import frame,done
from cache_model_load_plan import plan
class Tests(unittest.TestCase):
    def test_registry(self):
        with tempfile.TemporaryDirectory() as d:
            r=Registry(str(Path(d)/"db"));self.assertTrue(r.register("t","m","v","a"*64));self.assertFalse(r.register("t","m","v","b"*64));self.assertIsNone(r.resolve("u","m","v"))
    def test_circuit(self):
        t=[0];c=Circuit(1,5,lambda:t[0]);self.assertTrue(c.allow());c.record(False);self.assertFalse(c.allow());t[0]=6;self.assertTrue(c.allow());self.assertFalse(c.allow());c.record(True);self.assertTrue(c.allow())
    def test_sse(self):
        self.assertEqual(frame({"x":1}),b'data: {"x":1}\n\n');self.assertEqual(done(),b"data: [DONE]\n\n")
    def test_plan(self):
        self.assertIsNone(plan([dict(id="a",healthy=True,loaded={},free_bytes=1)],"m",2))
