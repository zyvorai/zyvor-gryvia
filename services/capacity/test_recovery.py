import tempfile
import time
import unittest
from pathlib import Path
from datetime import datetime, timezone
from concurrent.futures import ThreadPoolExecutor

from capacity import Capacity
from federated import FederatedCapacity
from workload_binding import WorkloadBinding
from recovery import Recovery, checkpoint_module

MODEL='a'*64
DATASET='b'*64


class RecoveryTest(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root=Path(tmp.name)
        self.store=Capacity(self.root/'db')
        self.f=FederatedCapacity(self.store)
        self.b=WorkloadBinding(self.store)
        self.r=Recovery(self.store)
        self.t=int(time.time())
        self.f.policy('alice',2,['eu'])
        self.observe('source',self.t-20,rate=1)
        self.observe('target',self.t-20,rate=2)
        self.b.node('source','p','src-node')
        self.b.node('target','p','dst-node')
        self.b.namespace('alice','source','alice')
        self.b.namespace('alice','target','alice')
        self.f.reserve('alice','old',now=self.t-20,resource='nvidia.com/gpu',sku='H100',
                       count=2,memory=80000,start=self.t-10,end=self.t+300,max_charge=10000,
                       regions=[],datasets=['train'],exclude_clusters=[])
        binding=self.b.prepare('alice','old',image='repo/image@sha256:'+'c'*64,command=['train'],now=self.t-10)
        self.b.submitted('alice','old',uid='source-uid',fingerprint=binding['fingerprint'])
        self.r.register('alice','old',logical_job='trainer',model=MODEL,dataset=DATASET,source_store='src-store',rpo=60)
        self.replica=checkpoint_module()
        from fenced_checkpoint import CheckpointStore
        self.ckpt=CheckpointStore(self.root/'source','src-store','trainer',MODEL,DATASET)
        self.archive=self.replica.FileArchive(self.root/'archive')
        self.ckpt.begin(0,'attempt',2)
        self.ckpt.publish(1,'attempt',4,0,b'rank0')
        self.ckpt.publish(1,'attempt',4,1,b'rank1')
        self.ckpt.commit(1,'attempt',4)
        self.manifest=self.replica.backup(self.ckpt,self.archive)
        commit=self.replica.read_manifest(self.archive,self.manifest)['record']['committedAt']
        self.incident=max(self.t+3,int(datetime.fromisoformat(commit).timestamp())+1)
        self.now=self.incident+2
        self.r.quarantine('source','p','i1','ecc',self.incident,now=self.now)
        self.observe('target',self.now)
        self.b.finished('alice','old',uid='source-uid',confirmed_no_workloads=True)

    def observe(self,cluster,at,rate=2,ready=True):
        self.f.observe(cluster,'p','eu','onprem','nvidia.com/gpu','H100',2,80000,rate,at,ready,['train'],at)

    def recover(self,**kwargs):
        args=dict(archive=(self.root/'archive').as_uri(),manifest=self.manifest,incident='i1',
                  destination_cluster='target',destination_store='dst-store',source_fenced_generation=2,
                  fence_reference='external-fence',fenced_at=self.incident+1,source_permanently_fenced=True,
                  start=self.now+1,max_charge=10000,now=self.now)
        args.update(kwargs)
        return self.r.recover('alice','old','new',**args)

    def test_verified_recovery_and_restore(self):
        result=self.recover()
        self.assertEqual(result['target']['cluster'],'target')
        self.assertEqual(self.f.get('alice','old')['state'],'recovered')
        self.assertEqual(self.recover(),result)
        from fenced_checkpoint import CheckpointStore
        dest=CheckpointStore(self.root/'destination','dst-store','trainer',MODEL,DATASET)
        self.replica.restore(dest,self.archive,self.manifest,result['restore_approval'],
                             datetime.fromtimestamp(self.now,timezone.utc))
        dest.begin(2,'replacement',2)
        self.assertEqual(dest.restore(3,'replacement',1),(b'rank1',4))

    def test_standby_consumed_only_by_verified_transfer(self):
        with self.store.tx() as c:
            c.execute("INSERT INTO federation_standby VALUES ('target','p','alice','old',NULL)")
        with self.assertRaises(ValueError):
            self.recover(max_charge=1)
        with self.store.tx() as c:
            self.assertIsNone(c.execute('SELECT target FROM federation_standby').fetchone()[0])
        self.assertEqual(self.recover()['target']['pool'],'p')
        with self.store.tx() as c:
            self.assertEqual(c.execute('SELECT target FROM federation_standby').fetchone()[0],'new')

    def test_failed_admission_rolls_back_source(self):
        with self.assertRaises(ValueError):
            self.recover(max_charge=1)
        self.assertEqual(self.f.get('alice','old')['state'],'held')
        self.assertEqual(self.recover()['target']['id'],'new')

    def test_checkpoint_corruption_and_missing_fence(self):
        with self.assertRaises(ValueError):
            self.recover(source_permanently_fenced=False)
        m=self.replica.read_manifest(self.archive,self.manifest)
        blob=self.root/'archive'/'blobs'/m['record']['ranks'][0]['sha256']
        blob.write_bytes(b'corrupt')
        with self.assertRaises(ValueError):
            self.recover()
        self.assertEqual(self.f.get('alice','old')['state'],'held')

    def test_identity_and_rpo(self):
        with self.assertRaises(ValueError):
            self.recover(destination_cluster='source')
        with self.store.tx() as c:
            c.execute("UPDATE recovery_identity SET rpo=0 WHERE tenant='alice'")
        with self.assertRaises(ValueError):
            self.recover()

    def test_source_not_finished_cannot_release(self):
        with self.store.tx() as c:
            c.execute("UPDATE workload_binding SET state='submitted' WHERE tenant='alice'")
        with self.assertRaises(ValueError):
            self.recover()
        self.assertEqual(self.f.get('alice','old')['state'],'held')

    def test_concurrent_recovery_is_idempotent(self):
        with ThreadPoolExecutor(max_workers=3) as ex:
            result=list(ex.map(lambda _:self.recover(),range(3)))
        self.assertTrue(all(r==result[0] for r in result))
        with self.store.tx() as c:
            self.assertEqual(c.execute('SELECT COUNT(*) FROM recovery_transfer').fetchone()[0],1)

    def test_quarantine_persists_across_inventory_and_clear(self):
        self.observe('source',self.now,rate=1)
        with self.store.tx() as c:
            self.assertTrue(self.f.blocked(c,'source','p'))
        with self.assertRaises(ValueError):
            self.r.clear('source','p','i1',diagnostics_passed=True,confirmed_no_workloads=True,now=self.now)
        self.recover()
        self.r.clear('source','p','i1',diagnostics_passed=True,confirmed_no_workloads=True,now=self.now)
        with self.store.tx() as c:
            self.assertFalse(self.f.blocked(c,'source','p'))
        self.assertIsNotNone(self.r.incidents()[0]['cleared'])

    def test_clear_does_not_remove_permanent_fence(self):
        self.recover()
        self.observe('source',self.now,rate=1)
        with self.store.tx() as c:
            c.execute('INSERT INTO federation_pool_fence VALUES (?,?)',('source','p'))
        self.r.clear('source','p','i1',diagnostics_passed=True,confirmed_no_workloads=True,now=self.now)
        with self.store.tx() as c:
            self.assertTrue(self.f.blocked(c,'source','p'))

    def test_quarantined_pool_excluded_even_after_refresh(self):
        self.observe('source',self.now,rate=0)
        req=dict(resource='nvidia.com/gpu',sku='H100',count=2,memory=80000,
                 start=self.t+300,end=self.t+400,max_charge=10000,regions=[],datasets=['train'],
                 exclude_clusters=[],now=self.now)
        self.assertEqual([p['cluster'] for p in self.f.plan('alice',**req)['candidates']],['target'])
