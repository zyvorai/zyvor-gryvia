import unittest
from cache_routing import replicas,read_order

class RoutingTests(unittest.TestCase):
    def test_stability(self):
        peers=["a","b","c","d"]
        r=replicas("tenant","a"*64,peers,2)
        self.assertEqual(r,replicas("tenant","a"*64,list(reversed(peers)),2))
        removed=next(p for p in peers if p not in r)
        self.assertEqual(r,replicas("tenant","a"*64,[p for p in peers if p!=removed],2))
    def test_health(self):
        health={"a":{"healthy":False,"timestamp":99},"b":{"healthy":True,"timestamp":1,"latency_ms":1},"c":{"healthy":True,"timestamp":99,"latency_ms":5}}
        self.assertEqual(read_order(["a","b","c"],health,100),["c","b","a"])
if __name__=="__main__":unittest.main()
