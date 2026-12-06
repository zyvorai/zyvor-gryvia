import unittest
from cache_worker_registry import Registry
from cache_admission import Admission
class Tests(unittest.TestCase):
    def test_registry(self):
        now=[0];r=Registry(ttl=5,clock=lambda:now[0])
        token=r.register("a","decode",["m"],1)
        name,lease=r.reserve("decode","m")
        self.assertIsNone(r.reserve("decode","m"))
        self.assertTrue(r.release(name,lease))
        now[0]=4;r.heartbeat("a",token)
        now[0]=10
        self.assertIsNone(r.reserve("decode","m"))
    def test_admission(self):
        a=Admission(2,1)
        with a.admit("x"):
            with self.assertRaises(OverflowError):
                with a.admit("x"):pass
            with a.admit("y"):self.assertEqual(a.count,2)
        self.assertEqual(a.count,0)
