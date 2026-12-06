import unittest
from cache_backend_pool import Pool
class Tests(unittest.TestCase):
    def test_model_selection(self):
        p=Pool({"a":(["a"],lambda t,b:1),"b":(["b"],lambda t,b:2)})
        self.assertEqual(p("t",{"model":"b"}),2)
        with self.assertRaises(RuntimeError):p("t",{"model":"c"})
    def test_failure_no_replay(self):
        calls=[]
        def fail(t,b):
            calls.append(1);raise RuntimeError("failed")
        p=Pool({"a":(["m"],fail),"b":(["m"],lambda t,b:2)})
        for _ in range(3):
            with self.assertRaises(RuntimeError):p("t",{"model":"m"})
        self.assertEqual(p("t",{"model":"m"}),2)
        self.assertEqual(len(calls),3)
