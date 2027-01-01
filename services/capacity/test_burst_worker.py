import json
import sys
import tempfile
import unittest
from pathlib import Path

from burst_worker import AdapterError, BurstWorker, ExecutableAdapter
from bursting import Bursting
from capacity import Capacity
from federated import FederatedCapacity


class FakeAdapter:
    def __init__(self):
        self.calls=[]
        self.result=None

    def reconcile(self, command):
        self.calls.append(dict(command))
        if isinstance(self.result, Exception):
            raise self.result
        return dict(command_id=command['command_id'], **self.result)


class WorkerTest(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.store=Capacity(Path(tmp.name)/'db')
        self.b=Bursting(self.store)
        self.f=FederatedCapacity(self.store)
        self.f.policy('alice',4,['eu'])
        self.b.offer('offer','aws','eu','nvidia.com/gpu','H100',80000,1,4,10,False,['train','other'])
        self.b.create('alice','a',now=100,resource='nvidia.com/gpu',sku='H100',
                      count=2,memory=80000,start=150,end=200,max_charge=10000,
                      regions=[],datasets=['train'],exclude_clusters=[],allow_spot=False)
        self.now=100
        self.adapter=FakeAdapter()
        self.w=BurstWorker(self.b,{'aws':self.adapter},clock=lambda:self.now)

    def ready(self,**kwargs):
        result=dict(status='ready',instance='aws-instance',cluster='cluster',pool='pool',
                    observed=self.now,provider='aws',region='eu',resource='nvidia.com/gpu',
                    sku='H100',count=2,memory=80000,exclusive=True,datasets=['train','other'])
        result.update(kwargs)
        return result

    def test_end_to_end(self):
        self.adapter.result=self.ready()
        self.assertEqual(self.w.tick()['applied'],1)
        self.assertEqual(self.b.get('alice','a')['state'],'ready')
        self.b.drain('alice','a',now=101)
        self.now=102
        self.adapter.result=dict(status='drained',instance='aws-instance',confirmed_no_workloads=True)
        # The same tick can discover the new terminate command. A drain
        # response is not a valid termination receipt.
        self.assertEqual(self.w.tick()['applied'],1)
        self.assertEqual(self.b.get('alice','a')['state'],'terminating')
        self.now=108
        self.adapter.result=dict(status='absent',instance='aws-instance',confirmed_absent=True)
        self.assertEqual(self.w.tick()['applied'],1)
        self.assertEqual(self.b.get('alice','a')['state'],'terminated')

    def test_retry_durable_and_deadline(self):
        self.adapter.result=AdapterError('unknown provider outcome')
        self.assertEqual(self.w.tick()['retry'],1)
        self.assertEqual(self.b.get('alice','a')['state'],'pending')
        other=BurstWorker(Bursting(Capacity(self.store.path)),{'aws':self.adapter},clock=lambda:self.now)
        self.assertEqual(other.tick()['skipped'],1)
        self.now=141
        self.adapter.result={'status':'pending'}
        self.assertEqual(other.tick()['pending'],1)
        self.assertFalse(self.adapter.calls[-1]['allow_create'])
        self.assertEqual(self.adapter.calls[0]['command_id'],self.adapter.calls[-1]['command_id'])

    def test_shape_and_catalog_datasets(self):
        self.adapter.result=self.ready(count=1)
        self.assertEqual(self.w.tick()['retry'],1)
        self.now=105
        self.adapter.result=self.ready(datasets=['train'])
        self.assertEqual(self.w.tick()['retry'],1)
        self.now=115
        self.adapter.result=self.ready()
        self.assertEqual(self.w.tick()['applied'],1)

    def test_unconfirmed_absence_not_failure(self):
        self.adapter.result=dict(status='absent',confirmed_no_allocation=False)
        self.assertEqual(self.w.tick()['retry'],1)
        self.now=105
        self.adapter.result=dict(status='absent',confirmed_no_allocation=True)
        self.assertEqual(self.w.tick()['applied'],1)
        self.assertEqual(self.b.get('alice','a')['state'],'failed')

    def test_lease_prevents_duplicate_local_poll_and_recovers(self):
        command=self.b.commands(now=100)[0]
        claim=self.w._claim(command['command_id'],100)
        self.assertIsNotNone(claim)
        self.assertEqual(self.w.tick()['skipped'],1)
        self.now=461
        self.adapter.result=dict(status='absent',confirmed_no_allocation=True)
        self.assertEqual(self.w.tick()['applied'],1)

    def test_executable_protocol(self):
        adapter=ExecutableAdapter([sys.executable,'-c',
            'import json,sys; c=json.load(sys.stdin); print(json.dumps({"command_id":c["command_id"],"status":"pending"}))'])
        self.assertEqual(adapter.reconcile({'command_id':'x'}),{'command_id':'x','status':'pending'})
        with self.assertRaises(ValueError):
            ExecutableAdapter(['relative'])
        with self.assertRaises(AdapterError):
            ExecutableAdapter([sys.executable,'-c','print("invalid")']).reconcile({})

    def test_no_provider_adapter(self):
        worker=BurstWorker(self.b,{},clock=lambda:self.now)
        self.assertEqual(worker.tick()['retry'],1)
        self.assertEqual(self.b.get('alice','a')['state'],'pending')
