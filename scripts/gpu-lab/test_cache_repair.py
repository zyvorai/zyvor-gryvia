import hashlib
import unittest
from cache_cluster import ClusterCache
from cache_repair import repair,prewarm

class RepairTests(unittest.TestCase):
    def test_repair(self):
        c=ClusterCache("t",{"https://new.example":"n"*32},1,1)
        data=b"hello"
        digest=hashlib.sha256(data).hexdigest()
        def reader(url,**kwargs):
            return data if "old.example" in url else None
        result=repair(c,digest,{"https://old.example":"o"*32},reader=reader,sender=lambda *a:True)
        self.assertEqual(result["state"],"acknowledged")
        self.assertEqual(repair(c,digest,{},reader=lambda *a,**k:None)["state"],"source_missing")
    def test_prewarm(self):
        c=ClusterCache("t",{"https://new.example":"n"*32},1,1)
        result=prewarm(c,[b"a",b"b"],max_bytes=1,sender=lambda *a:True)
        self.assertEqual(len(result["results"]),1)
        self.assertEqual(result["bytes_attempted"],1)
if __name__=="__main__":unittest.main()
