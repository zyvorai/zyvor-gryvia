import hashlib
import http.client
import threading
import unittest
from http.server import HTTPServer
from cache_store import CacheStore
from cache_server import handler

class ServerTests(unittest.TestCase):
    def test_requests(self):
        server=HTTPServer(("127.0.0.1",0),handler(CacheStore(32,16),{"a":"a"*32,"b":"b"*32}))
        thread=threading.Thread(target=server.serve_forever,daemon=True)
        thread.start()
        def req(method,path,token=None,body=None):
            c=http.client.HTTPConnection("127.0.0.1",server.server_port,timeout=2)
            try:
                c.request(method,path,body=body,headers={"Authorization":"Bearer "+token} if token else {})
                r=c.getresponse()
                return r.status,r.read()
            finally:c.close()
        try:
            data=b"cache"
            path="/cache/"+hashlib.sha256(data).hexdigest()
            self.assertEqual(req("GET",path)[0],401)
            self.assertEqual(req("PUT",path,"a"*32,b"wrong")[0],400)
            self.assertEqual(req("PUT",path,"a"*32,data)[0],201)
            self.assertEqual(req("GET",path,"b"*32)[0],404)
            self.assertEqual(req("GET",path,"a"*32),(200,data))
        finally:
            server.shutdown()
            server.server_close()
            thread.join()
if __name__=="__main__":unittest.main()
