import unittest
from cache_replication import replicate

class ReplicationTests(unittest.TestCase):
    def test_partial(self):
        peers=[("https://a.example","a"*32),("https://b.example","b"*32)]
        send=lambda url,token,data: token=="a"*32
        self.assertTrue(replicate(b"x",peers,1,send=send)["quorum_met"])
        self.assertFalse(replicate(b"x",peers,2,send=send)["quorum_met"])
    def test_duplicate(self):
        with self.assertRaises(ValueError):
            replicate(b"x",[("https://a.example","a"*32),("https://A.example:443","b"*32)],2)
if __name__=="__main__":unittest.main()
