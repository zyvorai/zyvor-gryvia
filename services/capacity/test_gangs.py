import tempfile
import unittest
from pathlib import Path
from decimal import Decimal
from concurrent.futures import ThreadPoolExecutor

from capacity import Capacity
from bursting import Bursting
from cloud_quotes import CloudQuotes
from cloud_supply import Supply
from procurement import Procurement
from gangs import Gangs
from workload_binding import WorkloadBinding

NOW=1700000100


class GangTest(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory();self.addCleanup(tmp.cleanup)
        self.store=Capacity(Path(tmp.name)/'db')
        self.b=Bursting(self.store)
        self.b.federation.policy('alice',12,['eu'])
        self.b.offer('a','aws','eu','nvidia.com/gpu','H100',80000,100,16,10,False,[])
        self.p=Procurement(self.store);self.p.limit('alice',max_gpus=12,max_charge=500000)
        self.prices=CloudQuotes(self.store,{'aws':lambda s,t:(t-1,Decimal('3.6'))})
        self.prices.pin('a',spec=dict(provider='aws',region='eu',sku='H100',memory=80000,spot=False,
            gpu_count=4,currency='USD',cloud_region='eu-1',zone='eu-1a',instance='machine'))
        self.s=Supply(self.store,{'aws':lambda s,t:dict(marketed=True,quotas=[
            dict(scope='region',metric='cores',per_instance=4,limit=32,used=0)])})
        self.s.pin('a',spec=dict(provider='aws',spot=False,gpu_count=4,cloud_region='eu-1',
            zone='eu-1a',instance='machine',account='account',quotas=[dict(scope='region',metric='cores',per_instance=4)]))
        self.prices.sample('a',now=NOW);self.s.sample('a',now=NOW)
        for i in range(3):self.s.attest('a',observed=NOW-60+30*i,instances=4,reference=f'supply-{i}',now=NOW)
        self.g=Gangs(self.store)
        self.binding=WorkloadBinding(self.store);self.binding.namespace('alice','cluster','alice')

    def req(self,**changes):
        req=dict(resource='nvidia.com/gpu',sku='H100',count=8,memory=80000,start=NOW+30,end=NOW+100,
                 max_charge=500000,regions=[],datasets=[],exclude_clusters=[],allow_spot=False)
        req.update(changes);return req

    def create(self,id='g',**changes):
        args=dict(offer='a',cluster='cluster',nodes=2,request=self.req(),now=NOW)
        args.update(changes);return self.g.create('alice',id,**args)

    def ready(self,member,now=NOW+1,cluster='cluster'):
        n=member['ordinal']
        self.b.ready('alice',member['intent'],instance=f'vm-{n}',cluster=cluster,pool=f'pool-{n}',
                     observed=now,now=now,node=f'node-{n}',node_uid=f'uid-{n}',provider_id=f'aws:///vm-{n}')

    def attest(self,now=NOW+2):
        self.g.topology('alice','g',observed=now,members=['aws:///vm-0','aws:///vm-1'],reference='fabric',now=now)

    def reserve(self):
        g=self.create()
        for member in g['members']:self.ready(member)
        self.attest()
        return self.g.tick('alice','g',now=NOW+2)

    def test_complete_gang_atomic_reservation(self):
        g=self.create();self.assertEqual(g['charge'],200000)
        self.ready(g['members'][0])
        with self.store.tx() as c:
            self.assertTrue(self.b.federation.blocked(c,'cluster','pool-0'))
            self.assertEqual(c.execute('SELECT COUNT(*) FROM federation_hold').fetchone()[0],0)
        self.ready(g['members'][1])
        self.assertEqual(self.g.tick('alice','g',now=NOW+2)['state'],'provisioning')
        self.attest()
        self.assertEqual(self.g.tick('alice','g',now=NOW+2)['state'],'reserved')
        with self.store.tx() as c:
            self.assertFalse(self.b.federation.blocked(c,'cluster','pool-0'))
            self.assertEqual(c.execute('SELECT SUM(count) FROM federation_hold').fetchone()[0],8)
        self.assertEqual(self.g.tick('alice','g',now=NOW+3)['state'],'reserved')
        with self.assertRaises(ValueError): self.b.federation.cancel('alice',g['members'][0]['hold'],now=NOW+3)

    def test_partial_failure_rollback_and_unknown_reconcile(self):
        g=self.create();a,b=g['members'];self.ready(a)
        self.b.failed('alice',b['intent'],confirmed_no_allocation=True,now=NOW+2)
        self.assertEqual(self.g.tick('alice','g',now=NOW+2)['state'],'aborting')
        self.assertEqual(self.b.get('alice',a['intent'])['state'],'draining')
        self.b.drained('alice',a['intent'],confirmed_no_workloads=True,now=NOW+3)
        self.b.terminated('alice',a['intent'],instance='vm-0',confirmed_absent=True,now=NOW+4)
        self.assertEqual(self.g.tick('alice','g',now=NOW+4)['state'],'closed')

    def test_cancel_pending_late_ready_fenced(self):
        g=self.create();self.g.cancel('alice','g',now=NOW+1)
        a,b=g['members']
        self.assertFalse(self.b.allow_create('alice',a['intent'],now=NOW+1))
        self.assertEqual(self.b.get('alice',a['intent'])['state'],'pending')
        self.ready(a,now=NOW+2)
        self.assertEqual(self.b.get('alice',a['intent'])['state'],'draining')
        self.assertEqual(self.b.get('alice',b['intent'])['state'],'pending')

    def test_concurrent_budget_and_quota_claim(self):
        with ThreadPoolExecutor(max_workers=2) as e:
            r=list(e.map(lambda _:self.create(),range(2)))
        self.assertEqual(r[0]['members'],r[1]['members'])
        with self.assertRaises(ValueError): self.create('g2')
        req=self.req(count=8);req.pop('allow_spot')
        self.assertEqual(self.b.federation.plan('alice',now=NOW,**req)['reason'],'tenant_quota')

    def test_mismatched_topology_and_cluster(self):
        g=self.create();self.ready(g['members'][0]);self.ready(g['members'][1],cluster='other')
        with self.assertRaises(ValueError):
            self.g.topology('alice','g',observed=NOW+2,members=['aws:///vm-0','wrong'],reference='bad',now=NOW+2)
        self.assertEqual(self.g.tick('alice','g',now=NOW+2)['state'],'aborting')

    def test_member_interrupt_fences_entire_group(self):
        g=self.reserve()
        a,b=g['members']
        self.b.interrupt('alice',a['intent'],incident='notice',observed=NOW+3,now=NOW+3)
        with self.store.tx() as c:self.assertTrue(self.b.federation.blocked(c,b['cluster'],b['pool']))
        self.assertEqual(self.g.tick('alice','g',now=NOW+3)['state'],'aborting')
        with self.store.tx() as c:
            self.assertEqual(c.execute("SELECT COUNT(*) FROM federation_hold WHERE state='cancelled'").fetchone()[0],2)

    def test_sibling_inventory_guard_and_started_holds_retained(self):
        g=self.reserve()
        first=g['members'][0]
        with self.store.tx() as c:
            self.binding._admission(c,'alice',first['hold'],NOW+30)
            c.execute("UPDATE federation_pool SET ready=0 WHERE cluster='cluster' AND pool='pool-1'")
            with self.assertRaises(ValueError):
                self.binding._admission(c,'alice',first['hold'],NOW+30)
        self.g.cancel('alice','g',now=NOW+30)
        with self.store.tx() as c:
            self.assertEqual(c.execute("SELECT COUNT(*) FROM federation_hold WHERE state='held'").fetchone()[0],2)

    def test_new_evidence_blocks_creates(self):
        g=self.create()
        self.assertTrue(self.b.allow_create('alice',g['members'][0]['intent'],now=NOW))
        self.prices.sample('a',now=NOW+1)
        self.assertFalse(self.b.allow_create('alice',g['members'][0]['intent'],now=NOW+1))

    def test_late_admission_and_budget_rejected(self):
        with self.assertRaises(ValueError):self.create(request=self.req(max_charge=100000))
        g=self.create()
        self.ready(g['members'][0],now=NOW+31)
        self.assertEqual(self.b.get('alice',g['members'][0]['intent'])['state'],'draining')
        self.assertEqual(self.g.tick('alice','g',now=NOW+31)['state'],'aborting')


if __name__=='__main__': unittest.main()
