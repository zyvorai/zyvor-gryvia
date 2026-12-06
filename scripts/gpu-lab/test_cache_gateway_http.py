import unittest,io,hashlib,threading,http.client,json
from http.server import ThreadingHTTPServer
from cache_gateway_http import handler
from cache_rate_limit import Limiter
from cache_artifact_verify import verify
class Tests(unittest.TestCase):
    def test_rate(self):
        t=[0];l=Limiter(1,1,clock=lambda:t[0]);self.assertTrue(l.allow("a"));self.assertFalse(l.allow("a"));t[0]=1;self.assertTrue(l.allow("a"))
    def test_verify(self):
        self.assertTrue(verify(io.BytesIO(b"a"),hashlib.sha256(b"a").hexdigest(),1))
        with self.assertRaises(ValueError):verify(io.BytesIO(b"ab"),"a"*64,1)
    def test_http(self):
        server=ThreadingHTTPServer(("127.0.0.1",0),handler({"x"*32:"t"},lambda t,b:{"tenant":t},Limiter(1,1)))
        thread=threading.Thread(target=server.serve_forever);thread.start()
        try:
            c=http.client.HTTPConnection("127.0.0.1",server.server_port,timeout=3)
            c.request("POST","/v1/chat/completions",json.dumps({"model":"m","messages":[]}),{"Authorization":"Bearer "+"x"*32})
            r=c.getresponse();self.assertEqual(r.status,200);self.assertEqual(json.loads(r.read()),{"tenant":"t"});c.close()
        finally:server.shutdown();thread.join();server.server_close()
