import json
import tempfile
import threading
import unittest
import time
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
    def test_federation_api(self):
        now = int(time.time())
        pool = dict(cluster='eu1', pool='p1', region='eu', provider='cloud', resource='nvidia.com/gpu',
                    sku='H100', count=2, memory=80000, rate=5, observed=now, ready=True, datasets=[])
        policy = dict(tenant='alice', gpu_limit=2, regions=['eu'])
        self.assertEqual(self.post('federation/pools',pool,'alice-secret')[0],403)
        self.assertEqual(self.post('federation/policies',policy,'alice-secret')[0],403)
        self.assertEqual(self.post('federation/pools',pool,'admin')[0],201)
        self.assertEqual(self.post('federation/policies',policy,'admin')[0],201)
        request = dict(id='hold', resource='nvidia.com/gpu', sku='H100', count=2,
                       memory=80000, start=now+60, end=now+120, max_charge=1000)
        status, plan = self.post('federation/plan',request,'alice-secret')
        self.assertEqual(status,200)
        self.assertEqual(plan['candidates'][0]['cluster'],'eu1')
        self.assertEqual(self.post('federation/reserve',dict(request,tenant='bob'),'alice-secret')[0],403)
        self.assertEqual(self.post('federation/reserve',request,'alice-secret')[0],200)
        self.assertEqual(self.post('federation/get',{'id':'hold'},'alice-secret')[1]['state'],'held')
        self.assertEqual(self.post('federation/cancel',{'id':'hold'},'alice-secret')[1]['state'],'cancelled')
    def test_burst_api(self):
        now=int(time.time())
        offer=dict(id='offer',provider='cloud',region='eu',resource='nvidia.com/gpu',
                   sku='H100',memory=80000,rate=2,max_count=4,lead=10,spot=False,datasets=[])
        req=dict(id='burst',resource='nvidia.com/gpu',sku='H100',count=2,memory=80000,
                 start=now+60,end=now+120,max_charge=10000)
        self.assertEqual(self.post('federation/policies',dict(tenant='alice',gpu_limit=4,regions=['eu']),'admin')[0],201)
        self.assertEqual(self.post('burst/offer',offer,'alice-secret')[0],403)
        self.assertEqual(self.post('burst/offer',offer,'admin')[0],201)
        self.assertEqual(self.post('burst/forecast',req,'alice-secret')[1]['offers'][0]['offer'],'offer')
        self.assertEqual(self.post('burst/create',req,'alice-secret')[0],403)
        self.assertEqual(self.post('burst/create',dict(req,tenant='alice'),'admin')[1]['state'],'pending')
        self.assertEqual(self.post('burst/commands',{},'alice-secret')[0],403)
        self.assertEqual(self.post('burst/commands',{},'admin')[1]['commands'][0]['action'],'provision')
        self.assertEqual(self.post('burst/ready',dict(tenant='alice',id='burst',instance='inst',cluster='cloud1',
                               pool='p1',observed=int(time.time())),'admin')[1]['state'],'ready')
        self.assertEqual(self.post('burst/get',{'id':'burst'},'alice-secret')[1]['state'],'ready')
        self.assertEqual(self.post('federation/reserve',req,'alice-secret')[0],200)
        self.assertEqual(self.post('burst/drain',{'tenant':'alice','id':'burst'},'admin')[1]['state'],'draining')
        self.assertEqual(self.post('burst/drained',{'tenant':'alice','id':'burst','confirmed_no_workloads':True},'admin')[0],400)
    def test_malformed(self):
        self.assertEqual(self.post('reservations',{'id':'a'},'alice-secret')[0],400)

if __name__ == '__main__': unittest.main()
