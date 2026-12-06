import unittest
from cache_stream_guard import wrap
from cache_gateway_concurrency import Capacity
from cache_gateway_metrics import Metrics
from cache_gateway_guard import Rejected
class Tests(unittest.TestCase):
    def test_lifetime(self):
        c=Capacity(1,1);closed=[]
        def source(t,b):
            try:yield {"x":1}
            finally:closed.append(True)
        f=wrap(source,c,Metrics(),lambda t,m:True)
        with f("t",{"model":"m"}) as stream:
            self.assertEqual(next(stream),{"x":1})
            self.assertEqual(c.active,1)
            with self.assertRaises(Rejected):
                with f("t",{"model":"m"}):pass
        self.assertEqual(c.active,0);self.assertEqual(closed,[True])
