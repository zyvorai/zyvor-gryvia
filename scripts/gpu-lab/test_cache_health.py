import unittest
from cache_health import PeerHealth

class HealthTests(unittest.TestCase):
    def test_breaker(self):
        now=[100]
        h=PeerHealth(1,10,lambda:now[0])
        def bad(*a,**kw):raise OSError("offline")
        def good(*a,**kw):return b"x"
        args=("https://a.example","a"*32,b"x")
        self.assertFalse(h.probe(*args,reader=bad)["healthy"])
        self.assertFalse(h.probe(*args,reader=good)["healthy"])
        now[0]+=11
        self.assertTrue(h.probe(*args,reader=good)["healthy"])
        self.assertEqual(h.states[args[0]]["failures"],0)
if __name__=="__main__":unittest.main()
