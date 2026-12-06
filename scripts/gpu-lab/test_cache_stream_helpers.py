import unittest
from cache_stream_stats import Timing
from cache_usage_extract import usage
from cache_stream_deadline import bounded
from cache_model_catalog import catalog
class Tests(unittest.TestCase):
    def test_timing(self):
        t=Timing(iter([0,1,3]).__next__);t.chunk();t.chunk()
        self.assertEqual(t.snapshot()["mean_gap_seconds"],2)
    def test_usage(self):
        self.assertEqual(usage({"usage":{"prompt_tokens":2,"completion_tokens":3}})["total_tokens"],5)
        with self.assertRaises(ValueError):usage({"usage":{"prompt_tokens":-1,"completion_tokens":2}})
    def test_limit(self):
        with self.assertRaises(TimeoutError):list(bounded(iter([1,2]),100,max_chunks=1))
    def test_catalog(self):
        self.assertEqual(catalog("a",{"a":["m"],"b":["n"]})["data"][0]["id"],"m")
        self.assertEqual(catalog("c",{})["data"],[])
