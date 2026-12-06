import unittest,threading,http.client,json
from http.server import ThreadingHTTPServer
from cache_gateway_http import handler
from cache_gateway_guard import wrap
from cache_gateway_concurrency import Capacity
from cache_gateway_metrics import Metrics
from cache_rate_limit import Limiter
class Tests(unittest.TestCase):
    def test_status(self):
        capacity=Capacity(1,1)
        upstream=wrap(lambda t,b:{"ok":True},capacity,Metrics(),lambda t,m:m=="allowed")
        server=ThreadingHTTPServer(("127.0.0.1",0),handler({"x"*32:"t"},upstream,Limiter(100,100)))
        thread=threading.Thread(target=server.serve_forever);thread.start()
        def request(model):
            c=http.client.HTTPConnection("127.0.0.1",server.server_port,timeout=3)
            try:
                c.request("POST","/v1/chat/completions",json.dumps({"model":model,"messages":[]}),{"Authorization":"Bearer "+"x"*32})
                r=c.getresponse();r.read();return r.status
            finally:c.close()
        try:
            self.assertEqual(request("forbidden"),403)
            with capacity.acquire("t"):self.assertEqual(request("allowed"),429)
            self.assertEqual(request("allowed"),200)
        finally:server.shutdown();thread.join();server.server_close()
