import copy
import unittest
from unittest.mock import patch

import test_recovery as fixtures
from kube_executor import Executor, KubeError, verify_job
from recovery_worker import RestoreWorker
from test_kube_executor import FakeKube as _FakeKube


class FakeKube(_FakeKube):
    def __init__(self):
        super().__init__()
        self.pvc_uid='pvc-uid'
    def get_pvc(self,ns,name):
        return {'metadata':{'namespace':ns,'name':name,'uid':self.pvc_uid},
                'status':{'phase':'Bound'}}


class RestoreWorkerTest(unittest.TestCase):
    def setUp(self):
        self.f=fixtures.RecoveryTest()
        self.f.setUp()
        self.addCleanup(self.f.doCleanups)
        self.f.recover()
        self.now=self.f.now+1
        self.config=dict(root=str(self.f.root/'destination'),archive=(self.f.root/'archive').as_uri(),
                         pvc='ckpt',pvc_uid='pvc-uid',cluster='target',namespace='alice',
                         store_id='dst-store',mount_attested=True,image='repo/image@sha256:'+'d'*64,
                         command=['torchrun','--nproc-per-node=2','--max-restarts=0','fenced_train.py'])
        self.worker=RestoreWorker(self.f.store,clock=lambda:self.now)

    def enroll(self):
        self.worker.enroll('alice','new',self.config)

    def dest(self):
        return self.f.replica.CheckpointStore(self.config['root'],'dst-store','trainer',fixtures.MODEL,fixtures.DATASET)

    def test_verified_restore_and_native_executor(self):
        self.enroll()
        self.enroll()
        with self.assertRaises(ValueError):
            self.f.b.prepare('alice','new',image=self.config['image'],command=self.config['command'],now=self.now)
        self.assertEqual(self.worker.tick(),{'enrolled':1})
        state=self.dest().status()
        self.assertEqual(state['generation'],3)
        self.assertEqual(self.dest().restore(3,state['attempt'],1),(b'rank1',4))
        kube=FakeKube()
        executor=Executor(self.f.store,{'target':kube},clock=lambda:self.now)
        # Recreated PVC must not receive a trainer.
        kube.pvc_uid='replaced'
        self.assertEqual(executor.tick(),{'retry':1})
        self.assertEqual(kube.create_count,0)
        kube.pvc_uid='pvc-uid'
        self.assertEqual(executor.tick(),{'running':1})
        self.assertEqual(kube.create_count,1)
        pod=kube.job['spec']['template']['spec']
        self.assertEqual(pod['volumes'][0]['persistentVolumeClaim']['claimName'],'ckpt')
        env={x['name']:x['value'] for x in pod['containers'][0]['env']}
        self.assertEqual(env['GRYVIA_FENCED_ATTEMPT'],state['attempt'])
        self.assertEqual(env['GRYVIA_FENCED_GENERATION'],'3')
        self.assertEqual(self.worker.tick(),{'enrolled':1})
        self.assertEqual(executor.tick(),{'running':1})
        self.assertEqual(kube.create_count,1)
        manifest=copy.deepcopy(kube.job)
        kube.job['spec']['template']['spec']['containers'][0]['env'][0]['value']='wrong'
        with self.assertRaises(KubeError):
            verify_job(kube.job,manifest)

    def test_crash_after_begin_reconciles_same_generation(self):
        self.enroll()
        original=self.f.replica.CheckpointStore.begin
        def lost_response(store,*args):
            original(store,*args)
            raise RuntimeError('crash after generation CAS')
        with patch.object(self.f.replica.CheckpointStore,'begin',lost_response):
            self.assertEqual(self.worker.tick(),{'pending':1})
        self.assertEqual(self.worker.status()[0]['state'],'activating')
        self.assertEqual(self.dest().status()['generation'],3)
        restarted=RestoreWorker(self.f.store,clock=lambda:self.now)
        self.assertEqual(restarted.tick(),{'enrolled':1})
        self.assertEqual(self.dest().status()['generation'],3)

    def test_corruption_and_fence_block_dispatch(self):
        self.enroll()
        m=self.f.replica.read_manifest(self.f.archive,self.f.manifest)
        blob=self.f.root/'archive'/'blobs'/m['record']['ranks'][0]['sha256']
        blob.write_bytes(b'bad')
        self.assertEqual(self.worker.tick(),{'pending':1})
        self.assertEqual(self.worker.status()[0]['state'],'queued')
        self.assertEqual(self.worker.executor.status(),[])

    def test_wrong_scope_and_duplicate_config_rejected(self):
        with self.assertRaises(ValueError):
            self.worker.enroll('alice','new',dict(self.config,namespace='foreign'))
        self.enroll()
        with self.assertRaises(ValueError):
            self.worker.enroll('alice','new',dict(self.config,pvc_uid='other'))

    def test_wait_for_reservation_and_fenced_target(self):
        self.enroll()
        self.now=self.f.now
        self.assertEqual(self.worker.tick(),{'pending':1})
        self.now=self.f.now+1
        self.f.r.quarantine('target','p','target-failure','ecc',self.now,now=self.now)
        self.assertEqual(self.worker.tick(),{'pending':1})
        self.assertEqual(self.worker.executor.status(),[])

    def test_expired_target_never_imports_or_enrolls(self):
        self.enroll()
        self.now=self.f.t+301
        self.assertEqual(self.worker.tick(),{'pending':1})
        self.assertFalse((self.f.root/'destination').exists())
        self.assertEqual(self.worker.executor.status(),[])
