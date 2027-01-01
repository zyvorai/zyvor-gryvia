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
    def test_workload_api(self):
        now=int(time.time())
        pool=dict(cluster='local',pool='p1',region='eu',provider='onprem',
                  resource='nvidia.com/gpu',sku='H100',count=2,memory=80000,
                  rate=1,observed=now,ready=True,datasets=[])
        self.assertEqual(self.post('federation/pools',pool,'admin')[0],201)
        self.assertEqual(self.post('federation/policies',dict(tenant='alice',gpu_limit=2,regions=['eu']),'admin')[0],201)
        hold=dict(id='h',resource='nvidia.com/gpu',sku='H100',count=2,memory=80000,
                  start=now+2,end=now+60,max_charge=1000)
        self.assertEqual(self.post('federation/reserve',hold,'alice-secret')[0],200)
        self.assertEqual(self.post('workload/node',dict(cluster='local',pool='p1',node='gpu-node'),'admin')[0],201)
        self.assertEqual(self.post('workload/namespace',dict(tenant='alice',cluster='local',namespace='alice-jobs'),'admin')[0],201)
        request=dict(tenant='alice',hold='h',image='example/image@sha256:'+'a'*64,command=['train'])
        self.assertEqual(self.post('workload/prepare',request,'alice-secret')[0],403)
        while int(time.time())<now+2:
            time.sleep(0.05)
        status, job=self.post('workload/prepare',request,'admin')
        self.assertEqual(status,200)
        self.assertEqual(job['manifest']['metadata']['namespace'],'alice-jobs')
        result=self.post('workload/get',{'hold':'h'},'alice-secret')[1]
        self.assertNotIn('command',result)
        self.assertEqual(result['state'],'prepared')
        receipt=dict(tenant='alice',hold='h',uid='job-uid',fingerprint=job['fingerprint'])
        self.assertEqual(self.post('workload/submitted',receipt,'admin')[1]['state'],'submitted')
        self.assertEqual(self.post('workload/finished',dict(tenant='alice',hold='h',uid='job-uid',
                             confirmed_no_workloads=True),'admin')[1]['state'],'finished')
    def test_elasticity_api(self):
        now=int(time.time())
        policy=dict(tenant='alice',profile='train',resource='nvidia.com/gpu',sku='H100',
                    memory=80000,regions=[],datasets=[],exclude_clusters=[],allow_spot=False,
                    minimum=1,maximum=8,period=60,points=6,lead=30,duration=90,
                    headroom_bps=0,cooldown=60,max_charge=100000,elastic=True)
        self.assertEqual(self.post('federation/policies',dict(tenant='alice',gpu_limit=8,regions=['eu']),'admin')[0],201)
        self.assertEqual(self.post('elasticity/policy',policy,'alice-secret')[0],403)
        self.assertEqual(self.post('elasticity/policy',policy,'admin')[0],201)
        offer=dict(id='offer',provider='aws',region='eu',resource='nvidia.com/gpu',sku='H100',
                   memory=80000,rate=1,max_count=8,lead=10,spot=False,datasets=[])
        self.assertEqual(self.post('burst/offer',offer,'admin')[0],201)
        last=now-now%60
        for t in range(last-300,last+1,60):
            sample=dict(tenant='alice',profile='train',observed=t,demand=4,allocated=1)
            self.assertEqual(self.post('elasticity/sample',sample,'admin')[0],200)
        self.assertEqual(self.post('elasticity/sample',sample,'alice-secret')[0],403)
        status,plan=self.post('elasticity/forecast',{'profile':'train'},'alice-secret')
        self.assertEqual(status,200)
        self.assertTrue(plan['approval_allowed'])
        approval=dict(tenant='alice',profile='train',proposal=plan['proposal'])
        self.assertEqual(self.post('elasticity/approve',approval,'alice-secret')[0],403)
        self.assertEqual(self.post('elasticity/approve',approval,'admin')[1]['state'],'pending')
        self.assertEqual(self.post('elasticity/forecast',dict(tenant='bob',profile='train'),'alice-secret')[0],403)
        for count,throughput in ((4,200),(2,150)):
            for t in range(now-300,now-240,20):
                self.assertEqual(self.post('elasticity/benchmark',dict(tenant='alice',profile='train',
                    count=count,observed=t,throughput=throughput,latency=10,peak_memory=50000,
                    device_memory=80000,duration=120,success=True),'admin')[0],200)
        self.assertEqual(self.post('elasticity/rightsize',dict(profile='train',current=4,
                         min_throughput=100,max_latency=20,max_memory_bps=8000),'alice-secret')[1]['recommendation'],2)
    def test_quarantine_api(self):
        now=int(time.time())
        pool=dict(cluster='local',pool='p1',region='eu',provider='onprem',
                  resource='nvidia.com/gpu',sku='H100',count=2,memory=80000,
                  rate=1,observed=now-2,ready=True,datasets=[])
        self.assertEqual(self.post('federation/pools',pool,'admin')[0],201)
        incident=dict(cluster='local',pool='p1',incident='ecc1',reason='ecc',observed=now-1)
        self.assertEqual(self.post('recovery/quarantine',incident,'alice-secret')[0],403)
        self.assertEqual(self.post('recovery/quarantine',incident,'admin')[0],200)
        self.assertEqual(self.post('recovery/incidents',{},'admin')[1]['incidents'][0]['incident'],'ecc1')
        self.assertEqual(self.post('recovery/incidents',{},'alice-secret')[0],403)
        clear=dict(cluster='local',pool='p1',incident='ecc1',diagnostics_passed=True,confirmed_no_workloads=True)
        self.assertEqual(self.post('recovery/clear',clear,'admin')[0],400)
        pool['observed']=now
        self.assertEqual(self.post('federation/pools',pool,'admin')[0],201)
        self.assertEqual(self.post('recovery/clear',clear,'admin')[0],200)
        self.assertEqual(self.post('recovery/recover',{},'admin')[0],404)
    def test_malformed(self):
        self.assertEqual(self.post('reservations',{'id':'a'},'alice-secret')[0],400)

if __name__ == '__main__': unittest.main()
