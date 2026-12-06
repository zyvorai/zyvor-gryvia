import unittest,threading,urllib.request
from http.server import ThreadingHTTPServer
from cache_gateway_http import handler
from cache_gateway_metrics import Metrics
from cache_rate_limit import Limiter
class Tests(unittest.TestCase):
    def test_metrics(self):
        m=Metrics();m.observe(200,.5)
        s=ThreadingHTTPServer(("127.0.0.1",0),handler({"x"*32:"t"},lambda t,b:{},Limiter(1,1),m))
        t=threading.Thread(target=s.serve_forever);t.start()
        try:
            with urllib.request.urlopen(f"http://127.0.0.1:{s.server_port}/metrics",timeout=3) as r:
                self.assertIn(b'gryvia_gateway_requests_total{status="2xx"} 1',r.read())
        finally:s.shutdown();t.join();s.server_close()
