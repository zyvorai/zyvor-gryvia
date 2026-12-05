import json
import tempfile
import threading
import unittest
from pathlib import Path
from urllib.request import Request, urlopen
from urllib.error import HTTPError
from http.server import ThreadingHTTPServer
from capacity import Capacity
from api import handler

class APITest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.store = Capacity(Path(self.tmp.name)/'db')
        self.store.register_gpu('gpu1', 80000, 1000, 100)
        self.store.register_tenant('alice', 80000, 1000)
        self.server = ThreadingHTTPServer(('127.0.0.1', 0), handler(self.store, 'admin', {'alice':'alice-secret'}))
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
    def tearDown(self):
        self.server.shutdown(); self.thread.join(); self.server.server_close(); self.tmp.cleanup()
    def post(self, path, body, token):
        req = Request('http://127.0.0.1:%s/v1/%s' % (self.server.server_port,path), data=json.dumps(body).encode(), headers={'Content-Type':'application/json','Authorization':'Bearer '+token})
        try:
            with urlopen(req) as r: return r.status,json.load(r)
        except HTTPError as e:
            with e: return e.code,json.load(e)
    def test_auth(self):
        self.assertEqual(self.post('statements',{'start':0,'end':100},'bad')[0],401)
    def test_tenant_cannot_register(self):
        self.assertEqual(self.post('gpus',{'id':'x','memory':1},'alice-secret')[0],403)
    def test_tenant_isolation(self):
        self.assertEqual(self.post('statements',{'tenant':'bob','start':0,'end':100},'alice-secret')[0],403)
    def test_reserve_and_bill(self):
        data={'id':'lease1','memory':10000,'shares':250,'start':10,'end':20}
        self.assertEqual(self.post('reservations',data,'alice-secret')[0],200)
        self.assertEqual(self.post('reservations',data,'alice-secret')[0],200)
        status, result = self.post('statements',{'start':10,'end':20},'alice-secret')
        self.assertEqual(status,200)
        self.assertEqual(result['total_nanocurrency'],250000)
    def test_malformed(self):
        self.assertEqual(self.post('reservations',{'id':'a'},'alice-secret')[0],400)

if __name__ == '__main__': unittest.main()
