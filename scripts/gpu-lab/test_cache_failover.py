import hashlib
import unittest
from cache_failover import retrieve

class FailoverTests(unittest.TestCase):
    def test_fallback(self):
        data=b"cache"
        digest=hashlib.sha256(data).hexdigest()
        peers=[("https://a.example","a"*32),("https://b.example","b"*32),("https://c.example","c"*32)]
        def reader(url,**kw):
            if kw["token"]=="a"*32:raise OSError("unavailable")
            if kw["token"]=="b"*32:return b"corrupt"
            return data
        self.assertEqual(retrieve(digest,peers,reader=reader),data)
        self.assertIsNone(retrieve(digest,peers[:2],reader=reader))
if __name__=="__main__":unittest.main()
