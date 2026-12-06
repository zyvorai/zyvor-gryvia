import unittest
from cache_stream_router import Router
class Tests(unittest.TestCase):
    def test_selection(self):
        r=Router({"a":(["m"],lambda t,b:iter([1])),"b":(["n"],lambda t,b:iter([2]))})
        self.assertEqual(list(r("t",{"model":"n"})),[2])
        self.assertEqual(sum(r.active.values()),0)
    def test_close(self):
        r=Router({"a":(["m"],lambda t,b:iter([1,2]))})
        s=r("t",{"model":"m"});next(s);s.close();self.assertEqual(r.active["a"],0)
