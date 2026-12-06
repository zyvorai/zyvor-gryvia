import unittest,threading,urllib.request,json
from contextlib import contextmanager
from http.server import ThreadingHTTPServer
from cache_gateway_http import handler
from cache_rate_limit import Limiter
class Tests(unittest.TestCase):
    def test_stream(self):
        @contextmanager
        def source(t,b):yield iter([{"delta":"hello"},{"delta":"world"}])
        s=ThreadingHTTPServer(("127.0.0.1",0),handler({"x"*32:"t"},lambda t,b:{},Limiter(10,10),streaming=source))
        t=threading.Thread(target=s.serve_forever);t.start()
        try:
            req=urllib.request.Request(f"http://127.0.0.1:{s.server_port}/v1/chat/completions",data=json.dumps({"model":"m","messages":[],"stream":True}).encode(),headers={"Authorization":"Bearer "+"x"*32})
            with urllib.request.urlopen(req,timeout=3) as r:
                self.assertEqual(r.headers.get_content_type(),"text/event-stream")
                self.assertIn(b"data: [DONE]",r.read())
        finally:s.shutdown();t.join();s.server_close()
