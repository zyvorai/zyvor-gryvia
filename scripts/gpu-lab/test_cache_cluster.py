import unittest
from cache_cluster import ClusterCache

class ClusterTests(unittest.TestCase):
    def test_roundtrip(self):
        c=ClusterCache("tenant",{"https://a.example":"a"*32,"https://b.example":"b"*32},2,2)
        storage={}
        def send(url,token,data):
            storage[url]=data
            return True
        result=c.put(b"hello",send=send)
        self.assertTrue(result["quorum_met"])
        self.assertEqual(len(storage),2)
        def read(url,**kwargs):return storage[url]
        self.assertEqual(c.get(result["digest"],{},100,reader=read),b"hello")
if __name__=="__main__":unittest.main()
