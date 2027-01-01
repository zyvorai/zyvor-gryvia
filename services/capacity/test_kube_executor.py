import copy
import json
import tempfile
import unittest
from pathlib import Path
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import Mock

from capacity import Capacity
from federated import FederatedCapacity
from kube_executor import Executor, KubeClient, KubeError, verify_job
from workload_binding import WorkloadBinding


class FakeKube:
    def __init__(self):
        self.job=None
        self.create_count=0
        self.deletes=[]
        self.create_mode='normal'
        self.active_pods=False

    def get(self,ns,name):
        return copy.deepcopy(self.job)

    def create(self,ns,manifest):
        self.create_count+=1
        if self.create_mode=='unknown-absent':
            raise KubeError('unknown result')
        self.job=copy.deepcopy(manifest)
        self.job['metadata']['uid']='uid-1'
        if self.create_mode=='unknown-created':
            raise KubeError('unknown result')
        return copy.deepcopy(self.job)

    def delete(self,ns,name,uid):
        self.deletes.append((ns,name,uid))
        self.job=None

    def no_active_pods(self,ns,uid):
        return not self.active_pods


class ExecutorTest(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.store=Capacity(Path(tmp.name)/'db')
        self.f=FederatedCapacity(self.store)
        self.f.policy('alice',4,['eu'])
        self.f.observe('local','pool','eu','onprem','nvidia.com/gpu','H100',4,80000,1,100,True,[],100)
        self.f.reserve('alice','h',now=100,resource='nvidia.com/gpu',sku='H100',
                       count=2,memory=80000,start=110,end=160,max_charge=10000,
                       regions=[],datasets=[],exclude_clusters=[])
        self.b=WorkloadBinding(self.store)
        self.b.node('local','pool','gpu-node')
        self.b.namespace('alice','local','alice-jobs')
        self.prepared=self.b.prepare('alice','h',image='repo/image@sha256:'+'a'*64,command=['train'],now=110)
        self.now=110
        self.k=FakeKube()
        self.e=Executor(self.store,{'local':self.k},clock=lambda:self.now)

    def enroll(self):
        self.e.enroll('alice','h')

    def test_explicit_enrollment_and_completion(self):
        self.assertEqual(self.e.tick(),{})
        self.enroll()
        self.assertEqual(self.e.tick(),{'running':1})
        self.assertEqual(self.k.create_count,1)
        self.assertEqual(self.b.get('alice','h')['uid'],'uid-1')
        self.assertEqual(self.e.tick(),{'running':1})
        self.k.job['status']={'conditions':[{'type':'Complete','status':'True'}]}
        self.k.active_pods=True
        self.assertEqual(self.e.tick(),{'running':1})
        self.k.active_pods=False
        self.assertEqual(self.e.tick(),{'finished':1})
        self.assertEqual(self.e.tick(),{})
        self.assertEqual(self.k.create_count,1)

    def test_ambiguous_create_existing_recovered_after_restart(self):
        self.enroll()
        self.k.create_mode='unknown-created'
        self.assertEqual(self.e.tick(),{'retry':1})
        worker=Executor(Capacity(self.store.path),{'local':self.k},clock=lambda:self.now)
        self.assertEqual(worker.tick(),{'running':1})
        self.assertEqual(self.k.create_count,1)

    def test_ambiguous_create_absent_never_reissued(self):
        self.enroll()
        self.k.create_mode='unknown-absent'
        self.assertEqual(self.e.tick(),{'retry':1})
        for _ in range(3):
            self.assertEqual(self.e.tick(),{'awaiting-identity':1})
        self.assertEqual(self.k.create_count,1)
        self.assertEqual(self.e.status()[0]['outcome'],'awaiting-identity')

    def test_expiry_delete_uid_and_wait_for_pods(self):
        self.enroll()
        self.e.tick()
        self.now=160
        self.assertEqual(self.e.tick(),{'stopping':1})
        self.assertEqual(self.k.deletes[0][2],'uid-1')
        self.k.active_pods=True
        self.assertEqual(self.e.tick(),{'awaiting-identity':1})
        self.k.active_pods=False
        self.assertEqual(self.e.tick(),{'finished':1})

    def test_fence_and_unready(self):
        self.enroll()
        self.e.tick()
        with self.store.tx() as c:
            c.execute('INSERT INTO federation_pool_fence VALUES (?,?)',('local','pool'))
        self.assertEqual(self.e.tick(),{'stopping':1})

    def test_quarantine_stops_enrolled_workload(self):
        from recovery import Recovery
        self.enroll()
        self.e.tick()
        Recovery(self.store).quarantine('local','pool','ecc1','ecc',110,now=110)
        self.assertEqual(self.e.tick(),{'stopping':1})
        self.assertEqual(self.k.deletes[0][2],'uid-1')

    def test_fence_prevents_first_post(self):
        self.enroll()
        with self.store.tx() as c:
            c.execute('INSERT INTO federation_pool_fence VALUES (?,?)',('local','pool'))
        self.assertEqual(self.e.tick(),{'retry':1})
        self.assertEqual(self.k.create_count,0)

    def test_wrong_uid_never_deleted(self):
        self.enroll()
        self.e.tick()
        self.k.job['metadata']['uid']='foreign-uid'
        self.now=160
        self.assertEqual(self.e.tick(),{'retry':1})
        self.assertFalse(self.k.deletes)

    def test_foreign_existing_job_not_adopted(self):
        self.enroll()
        self.k.job=copy.deepcopy(self.prepared['manifest'])
        self.k.job['metadata']['uid']='existing'
        self.assertEqual(self.e.tick(),{'identity-conflict':1})
        self.assertEqual(self.k.create_count,0)

    def test_modified_job_spec_not_adopted(self):
        self.enroll()
        self.k.create_mode='unknown-created'
        self.e.tick()
        self.k.job['spec']['template']['spec']['containers'][0]['resources']['limits']['nvidia.com/gpu']=9
        self.assertEqual(self.e.tick(),{'retry':1})
        self.assertIsNone(self.b.get('alice','h')['uid'])

    def test_concurrent_claim_at_most_one_post(self):
        self.enroll()
        workers=[Executor(self.store,{'local':self.k},clock=lambda:self.now) for _ in range(4)]
        with ThreadPoolExecutor(max_workers=4) as ex:
            list(ex.map(lambda w:w.tick(),workers))
        self.assertEqual(self.k.create_count,1)


class KubeClientTest(unittest.TestCase):
    def test_uid_delete_precondition_and_allowlist(self):
        # Use a mock HTTP transport; no credentials or live server.
        client=object.__new__(KubeClient)
        client.namespaces={'allowed'}
        client._request=Mock(return_value={})
        client.delete('allowed','job','uid')
        args=client._request.call_args.args
        self.assertEqual(args[0],'DELETE')
        self.assertEqual(args[2]['preconditions'],{'uid':'uid'})
        self.assertEqual(args[2]['propagationPolicy'],'Foreground')
        with self.assertRaises(KubeError):
            client.get('other','job')

    def test_paginated_owned_pods(self):
        client=object.__new__(KubeClient)
        client.namespaces={'allowed'}
        page1={'metadata':{'continue':'next'},'items':[]}
        page2={'metadata':{},'items':[{'metadata':{'ownerReferences':[{'kind':'Job','uid':'uid'}]},
                                       'status':{'phase':'Running'}}]}
        client._request=Mock(side_effect=[page1,page2])
        self.assertFalse(client.no_active_pods('allowed','uid'))
        self.assertIn('continue=next',client._request.call_args.args[1])
