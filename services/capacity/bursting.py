"""Durable cloud-burst command and reconciliation ledger.

Provider adapters must deduplicate by command id, independently attest actual
allocation and drained workloads, and reconcile unknown cloud call outcomes.
No provider credentials, network calls or cloud SDKs belong in this module.
"""
import hashlib
import json

from capacity import integer
from federated import FederatedCapacity, MAX_TIME, label, labels
from placement import RESOURCE
from runtime import NODE


def canonical(value):
    return json.dumps(value, sort_keys=True, separators=(',', ':'))


class Bursting:
    def __init__(self, store):
        self.store = store
        self.federation = FederatedCapacity(store)
        with store.tx() as c:
            c.execute("""CREATE TABLE IF NOT EXISTS burst_offer(
                id TEXT PRIMARY KEY, provider TEXT NOT NULL, region TEXT NOT NULL,
                resource TEXT NOT NULL, sku TEXT NOT NULL, memory INTEGER NOT NULL,
                rate INTEGER NOT NULL, max_count INTEGER NOT NULL, lead INTEGER NOT NULL,
                spot INTEGER NOT NULL, datasets TEXT NOT NULL)""")
            c.execute("""CREATE TABLE IF NOT EXISTS burst_intent(
                tenant TEXT NOT NULL, id TEXT NOT NULL, offer TEXT NOT NULL REFERENCES burst_offer(id),
                request TEXT NOT NULL, count INTEGER NOT NULL, state TEXT NOT NULL,
                created INTEGER NOT NULL, updated INTEGER NOT NULL, instance TEXT,
                cluster TEXT, pool TEXT, notice_deadline INTEGER, estimate TEXT NOT NULL,
                PRIMARY KEY(tenant,id), UNIQUE(cluster,pool))""")
            c.execute('CREATE TABLE IF NOT EXISTS burst_retired_offer(id TEXT PRIMARY KEY REFERENCES burst_offer(id))')
            c.execute("""CREATE TABLE IF NOT EXISTS burst_standby_link(
                tenant TEXT NOT NULL,source TEXT NOT NULL,source_burst TEXT NOT NULL,intent TEXT NOT NULL,
                cancelled INTEGER NOT NULL DEFAULT 0,
                PRIMARY KEY(tenant,source),UNIQUE(tenant,intent),
                FOREIGN KEY(tenant,source) REFERENCES federation_hold(tenant,id),
                FOREIGN KEY(tenant,source_burst) REFERENCES burst_intent(tenant,id),
                FOREIGN KEY(tenant,intent) REFERENCES burst_intent(tenant,id))""")
            c.execute("""CREATE TABLE IF NOT EXISTS burst_lifecycle(
                tenant TEXT NOT NULL,intent TEXT NOT NULL,event TEXT NOT NULL,observed INTEGER NOT NULL,
                PRIMARY KEY(tenant,intent,event),FOREIGN KEY(tenant,intent) REFERENCES burst_intent(tenant,id))""")
            c.execute('CREATE INDEX IF NOT EXISTS burst_lifecycle_time ON burst_lifecycle(observed,event)')
            c.execute('CREATE INDEX IF NOT EXISTS burst_offer_state ON burst_intent(offer,state)')
            c.execute('CREATE UNIQUE INDEX IF NOT EXISTS burst_provider_instance ON burst_intent(instance) WHERE instance IS NOT NULL')
            # The optional procurement controller uses the same durable
            # intent/worker contract. Create the guard tables here so every
            # worker (including after restart) observes cancellation.
            c.execute("""CREATE TABLE IF NOT EXISTS procurement_limit(
                tenant TEXT PRIMARY KEY REFERENCES federation_policy(tenant),
                max_gpus INTEGER NOT NULL,charge TEXT NOT NULL)""")
            c.execute("""CREATE TABLE IF NOT EXISTS procurement_policy(
                tenant TEXT NOT NULL REFERENCES procurement_limit(tenant),job TEXT NOT NULL,
                spec TEXT NOT NULL,cancelled INTEGER NOT NULL DEFAULT 0,
                PRIMARY KEY(tenant,job))""")
            c.execute("""CREATE TABLE IF NOT EXISTS procurement_attempt(
                tenant TEXT NOT NULL,job TEXT NOT NULL,ordinal INTEGER NOT NULL,
                intent TEXT NOT NULL,charge TEXT NOT NULL,launch_until INTEGER NOT NULL,
                price_at INTEGER NOT NULL,quota_at INTEGER NOT NULL,supply_at INTEGER NOT NULL,
                PRIMARY KEY(tenant,job,ordinal),UNIQUE(tenant,intent),
                FOREIGN KEY(tenant,job) REFERENCES procurement_policy(tenant,job),
                FOREIGN KEY(tenant,intent) REFERENCES burst_intent(tenant,id))""")

            c.execute("""CREATE TABLE IF NOT EXISTS gang_member(
                tenant TEXT NOT NULL,gang TEXT NOT NULL,ordinal INTEGER NOT NULL,intent TEXT NOT NULL,
                hold TEXT NOT NULL,PRIMARY KEY(tenant,gang,ordinal),UNIQUE(tenant,intent),UNIQUE(tenant,hold),
                FOREIGN KEY(tenant,gang) REFERENCES gang_order(tenant,id),
                FOREIGN KEY(tenant,intent) REFERENCES burst_intent(tenant,id))""")

    @staticmethod
    def _event(c,tenant,intent,event,now):
        # First durable transition only; retries and repeated drain receipts
        # must never multiply historical outcomes.
        c.execute('INSERT OR IGNORE INTO burst_lifecycle VALUES (?,?,?,?)',(tenant,intent,event,now))

    def offer(self, id, provider, region, resource, sku, memory, rate, max_count,
              lead, spot, datasets):
        id, provider, region, sku = map(label, (id,provider,region,sku))
        if not isinstance(resource,str) or not RESOURCE.fullmatch(resource) or type(spot) is not bool:
            raise ValueError('invalid resource or spot flag')
        record = (id,provider,region,resource,sku,integer(memory),integer(rate,0),
                  integer(max_count,1,100000),integer(lead,1,86400),int(spot),
                  canonical(labels(datasets)))
        with self.store.tx() as c:
            old = c.execute('SELECT * FROM burst_offer WHERE id=?',(id,)).fetchone()
            if old:
                if tuple(old) != record:
                    raise ValueError('offer immutable; create a new offer identity')
                return
            c.execute('INSERT INTO burst_offer VALUES (?,?,?,?,?,?,?,?,?,?,?)',record)

    def retire(self,id):
        with self.store.tx() as c:
            c.execute('INSERT OR IGNORE INTO burst_retired_offer VALUES (?)',(label(id),))

    @staticmethod
    def _request(allow_spot, **request):
        if type(allow_spot) is not bool:
            raise ValueError('invalid spot preference')
        return dict(FederatedCapacity._request(**request),allow_spot=allow_spot)

    def _forecast(self,c,tenant,req,now):
        placement = {k:v for k,v in req.items() if k != 'allow_spot'}
        local = self.federation._plan(c,tenant,placement,now,30)
        result = dict(local=local, deficit=max(0,req['count']-local.get('max_eligible_capacity',0)),offers=[])
        if local['reason'] != 'no_eligible_capacity':
            return result
        policy = c.execute('SELECT * FROM federation_policy WHERE tenant=?',(tenant,)).fetchone()
        regions = set(json.loads(policy['regions']))
        if req['regions']:
            regions &= set(req['regions'])
        # Pending intents consume tenant quota even before a pool appears.
        # Conservatively count all in-flight, not just overlapping intents,
        # until ready, failed (no allocation), or terminated.
        inflight = c.execute("""SELECT COALESCE(SUM(count),0) FROM burst_intent
            WHERE tenant=? AND state IN ('pending','draining','terminating')
            AND NOT EXISTS (SELECT 1 FROM gang_member m JOIN gang_order g ON g.tenant=m.tenant AND g.id=m.gang
                WHERE m.tenant=burst_intent.tenant AND m.intent=burst_intent.id AND g.state IN ('provisioning','aborting'))""",(tenant,)).fetchone()[0]
        if req['count']+inflight > local['quota_remaining']:
            result['reason'] = 'pending_tenant_quota'
            return result
        for o in c.execute('''SELECT * FROM burst_offer o WHERE NOT EXISTS
            (SELECT 1 FROM burst_retired_offer r WHERE r.id=o.id) ORDER BY id''').fetchall():
            if (o['region'] not in regions or o['resource'] != req['resource']
                or o['sku'] != req['sku'] or o['memory'] < req['memory']
                or (o['spot'] and not req['allow_spot'])
                or not set(req['datasets']).issubset(json.loads(o['datasets']))
                or now+o['lead'] > req['start']):
                continue
            # Full gang, not the scalar deficit: cross-pool gangs are not
            # supported. Include provisioning lead time in estimated spend.
            # This is an estimate, not a provider billing guarantee.
            charge = o['rate']*req['count']*(req['end']-now)
            used = c.execute("""SELECT COALESCE(SUM(count),0) FROM burst_intent
                WHERE offer=? AND state NOT IN ('failed','terminated')""",(o['id'],)).fetchone()[0]
            if used+req['count'] <= o['max_count'] and charge <= req['max_charge']:
                result['offers'].append(dict(offer=o['id'],provider=o['provider'],region=o['region'],
                    spot=bool(o['spot']),count=req['count'],estimated_charge=charge,ready_by=now+o['lead']))
        result['offers'].sort(key=lambda x:(x['estimated_charge'],x['spot'],x['ready_by'],x['offer']))
        return result

    def forecast(self,tenant,*,now,**request):
        tenant=label(tenant); integer(now,0,MAX_TIME)
        with self.store.tx() as c:
            return self._forecast(c,tenant,self._request(**request),now)

    def create(self,tenant,id,*,now,**request):
        tenant,id=label(tenant),label(id); integer(now,0,MAX_TIME)
        req=self._request(**request)
        with self.store.tx() as c:
            return self._create(c,tenant,id,req,now)

    def _create(self,c,tenant,id,req,now):
        spec=canonical(req)
        old=c.execute('SELECT * FROM burst_intent WHERE tenant=? AND id=?',(tenant,id)).fetchone()
        if old:
            if old['request'] != spec:
                raise ValueError('idempotency conflict')
            return self._result(old)
        plan=self._forecast(c,tenant,req,now)
        if not plan['offers']:
            raise ValueError('no feasible burst offer')
        selected=plan['offers'][0]
        c.execute("""INSERT INTO burst_intent
            (tenant,id,offer,request,count,state,created,updated,estimate)
            VALUES (?,?,?,?,?,'pending',?,?,?)""",
            (tenant,id,selected['offer'],spec,req['count'],now,now,str(selected['estimated_charge'])))
        self._event(c,tenant,id,"requested",now)
        return self._result(self._row(c,tenant,id))


    @staticmethod
    def _row(c,tenant,id):
        row=c.execute('SELECT * FROM burst_intent WHERE tenant=? AND id=?',(label(tenant),label(id))).fetchone()
        if not row:
            raise ValueError('unknown burst')
        return row

    @staticmethod
    def _result(row):
        result=dict(row)
        result['request']=json.loads(result['request'])
        result['estimate']=int(result['estimate'])
        return result

    def get(self,tenant,id):
        with self.store.tx() as c:
            return self._result(self._row(c,tenant,id))

    @staticmethod
    def _standby_valid(c,tenant,intent,now):
        link=c.execute("""SELECT l.cancelled,h.state,h.end FROM burst_standby_link l
            JOIN federation_hold h ON h.tenant=l.tenant AND h.id=l.source
            WHERE l.tenant=? AND l.intent=?""",(tenant,intent)).fetchone()
        return not link or (not link['cancelled'] and link['state']=='held' and now<link['end'])

    @staticmethod
    def _procurement_valid(c,tenant,intent,now,*,launch):
        link=c.execute("""SELECT a.*,p.cancelled,p.spec,b.offer,b.request FROM procurement_attempt a
            JOIN procurement_policy p ON p.tenant=a.tenant AND p.job=a.job
            JOIN burst_intent b ON b.tenant=a.tenant AND b.id=a.intent
            WHERE a.tenant=? AND a.intent=?""",(tenant,intent)).fetchone()
        if not link:
            return True
        if link['cancelled'] or c.execute('SELECT 1 FROM burst_retired_offer WHERE id=?',(link['offer'],)).fetchone():
            return False
        if not launch:
            return now<=json.loads(link['request'])['start']
        if now>link['launch_until']:
            return False
        spec=json.loads(link['spec'])
        if spec['mode']=='demand':
            demand=c.execute('SELECT * FROM procurement_demand WHERE tenant=? AND job=?',
                             (tenant,link['job'])).fetchone()
            if not demand or not 0<=now-demand['observed']<=spec['max_age'] or demand['gpus']<spec['request']['count']:
                return False
        # A newer observation requires a fresh procurement decision, even
        # when the value improved. Never use unvalidated stale commitments.
        for table,key in (('cloud_price','price_at'),('supply_quota','quota_at'),
                          ('supply_attestation','supply_at')):
            row=c.execute(f'SELECT MAX(observed) FROM {table} WHERE offer=?',(link['offer'],)).fetchone()
            if row[0]!=link[key]:
                return False
        return True

    @staticmethod
    def _gang(c,tenant,intent):
        return c.execute("""SELECT g.*,m.hold,b.offer FROM gang_member m
            JOIN gang_order g ON g.tenant=m.tenant AND g.id=m.gang
            JOIN burst_intent b ON b.tenant=m.tenant AND b.id=m.intent
            WHERE m.tenant=? AND m.intent=?""",(tenant,intent)).fetchone()

    @classmethod
    def _gang_valid(cls,c,tenant,intent,now,*,launch):
        g=cls._gang(c,tenant,intent)
        if not g: return True
        if g['state']!='provisioning' or now>json.loads(g['spec'])['request']['start']:
            return False
        if c.execute('SELECT 1 FROM burst_retired_offer WHERE id=?',(g['offer'],)).fetchone():
            return False
        if not launch: return True
        if now>g['launch_until']: return False
        if c.execute("""SELECT 1 FROM gang_member m JOIN burst_intent b ON b.tenant=m.tenant AND b.id=m.intent
            WHERE m.tenant=? AND m.gang=? AND b.state IN ('failed','draining','terminating','terminated')""",
            (tenant,g['id'])).fetchone(): return False
        for table,key in (('cloud_price','price_at'),('supply_quota','quota_at'),('supply_attestation','supply_at')):
            if c.execute(f'SELECT MAX(observed) FROM {table} WHERE offer=?',(g['offer'],)).fetchone()[0]!=g[key]:
                return False
        return True

    def allow_create(self,tenant,id,*,now):
        with self.store.tx() as c:
            row=c.execute("""SELECT b.*,o.lead FROM burst_intent b JOIN burst_offer o ON b.offer=o.id
                WHERE b.tenant=? AND b.id=?""",(tenant,id)).fetchone()
            return bool(row and row['state']=='pending' and now<=json.loads(row['request'])['start']-row['lead']
                        and self._standby_valid(c,tenant,id,now)
                        and self._procurement_valid(c,tenant,id,now,launch=True)
                        and self._gang_valid(c,tenant,id,now,launch=True))

    def commands(self,*,now,limit=100,action=None):
        integer(limit,1,1000); integer(now,0,MAX_TIME)
        states={'provision':'pending','checkpoint-and-drain':'draining','terminate':'terminating'}
        if action is not None and action not in states:
            raise ValueError('invalid command action')
        with self.store.tx() as c:
            rows=c.execute("""SELECT b.*,o.provider,o.region,o.resource,o.sku,o.memory,o.rate,o.spot,o.lead,o.datasets AS offer_datasets
                FROM burst_intent b JOIN burst_offer o ON o.id=b.offer
                WHERE b.state IN ('pending','draining','terminating') AND (? IS NULL OR b.state=?)
                ORDER BY CASE b.state WHEN 'draining' THEN 0 WHEN 'terminating' THEN 1 ELSE 2 END,
                COALESCE(b.notice_deadline,1000000000000),b.created,b.tenant,b.id LIMIT ?""",
                (action,states.get(action),limit))
            commands=[]
            for r in rows:
                verb={'pending':'provision','draining':'checkpoint-and-drain','terminating':'terminate'}[r['state']]
                key=hashlib.sha256(canonical([r['tenant'],r['id'],verb]).encode()).hexdigest()
                command=dict(command_id=key,action=verb,**self._result(r))
                command['offer_datasets']=json.loads(command['offer_datasets'])
                if verb=='provision':
                    command['create_by']=command['request']['start']-r['lead']
                    guard=c.execute('SELECT launch_until FROM procurement_attempt WHERE tenant=? AND intent=?',
                                    (r['tenant'],r['id'])).fetchone()
                    if guard:
                        command['create_by']=min(command['create_by'],guard['launch_until'])
                    gang=self._gang(c,r['tenant'],r['id'])
                    if gang: command['create_by']=min(command['create_by'],gang['launch_until'])
                    command['allow_create']=(now<=command['create_by'] and self._standby_valid(c,r['tenant'],r['id'],now)
                                             and self._procurement_valid(c,r['tenant'],r['id'],now,launch=True)
                                             and self._gang_valid(c,r['tenant'],r['id'],now,launch=True))
                commands.append(command)
            return commands

    def verify_node_identity(self,cluster,pool,receipt):
        with self.store.tx() as c:
            mapping=c.execute('SELECT n.node,i.node_uid,i.provider_id FROM workload_node n JOIN workload_node_identity i ON i.cluster=n.cluster AND i.pool=n.pool WHERE n.cluster=? AND n.pool=?',(cluster,pool)).fetchone()
            identity=tuple(receipt.get(k) for k in ('node','node_uid','provider_id'))
            if (mapping or any(x is not None for x in identity)) and (not mapping or tuple(mapping)!=identity):
                raise ValueError('immutable node identity mismatch')

    def ready(self,tenant,id,*,instance,cluster,pool,observed,now,node=None,node_uid=None,provider_id=None):
        instance,cluster,pool=map(label,(instance,cluster,pool))
        integer(now,0,MAX_TIME); integer(observed,max(0,now-30),now)
        if any(v is not None for v in (node,node_uid,provider_id)):
            if not isinstance(node,str) or not NODE.fullmatch(node):
                raise ValueError('invalid trusted node mapping')
            label(node_uid)
            if not isinstance(provider_id,str) or not 1<=len(provider_id)<=512 or any(c.isspace() for c in provider_id):
                raise ValueError('invalid provider identity')

        with self.store.tx() as c:
            r=self._row(c,tenant,id)
            if r['state'] != 'pending':
                if (r['instance'],r['cluster'],r['pool']) == (instance,cluster,pool):
                    mapping=c.execute('SELECT n.node,i.node_uid,i.provider_id FROM workload_node n JOIN workload_node_identity i ON i.cluster=n.cluster AND i.pool=n.pool WHERE n.cluster=? AND n.pool=?',(cluster,pool)).fetchone()
                    if (mapping or node is not None) and (not mapping or tuple(mapping)!=(node,node_uid,provider_id)):
                        raise ValueError('immutable node identity mismatch')
                    return self._result(r)
                raise ValueError('not pending')
            req=json.loads(r['request'])
            # Never adopt an existing pool, even if its capacity is identical.
            if c.execute('SELECT 1 FROM federation_pool WHERE cluster=? AND pool=?',(cluster,pool)).fetchone():
                raise ValueError('pool already registered')
            o=c.execute('SELECT * FROM burst_offer WHERE id=?',(r['offer'],)).fetchone()
            # Adapter is trusted to verify provider allocation and device-plugin
            # count, shape, region, readiness and dataset staging before reporting.
            record=(cluster,pool,o['region'],o['provider'],o['resource'],o['sku'],
                    r['count'],o['memory'],o['rate'],observed,1,json.dumps(json.loads(o['datasets'])))
            self.federation._observe(c,record)
            c.execute('INSERT INTO federation_pool_scope VALUES (?,?,?,?)',(cluster,pool,tenant,req['end']))
            if node is not None:
                c.execute('INSERT INTO workload_node VALUES (?,?,?)',(cluster,pool,node))
                c.execute('INSERT INTO workload_node_identity VALUES (?,?,?,?)',(cluster,pool,node_uid,provider_id))

            link=c.execute('SELECT source FROM burst_standby_link WHERE tenant=? AND intent=?',(tenant,id)).fetchone()
            if link:
                c.execute('INSERT INTO federation_standby VALUES (?,?,?,?,NULL)',(cluster,pool,tenant,link['source']))
            gang=self._gang(c,tenant,id)
            if gang:
                c.execute('INSERT INTO gang_pool VALUES (?,?,?,?,?)',(cluster,pool,tenant,gang['id'],gang['hold']))
            state='ready' if (now < req['end'] and cluster not in req['exclude_clusters']
                              and self._standby_valid(c,tenant,id,now)
                              and self._procurement_valid(c,tenant,id,now,launch=False)
                              and self._gang_valid(c,tenant,id,now,launch=False)) else 'draining'
            if state=='draining':
                c.execute('INSERT INTO federation_pool_fence VALUES (?,?)',(cluster,pool))
            c.execute("""UPDATE burst_intent SET instance=?,cluster=?,pool=?,state=?,updated=?
                WHERE tenant=? AND id=?""",(instance,cluster,pool,state,now,tenant,id))
            self._event(c,tenant,id,"ready" if state=="ready" else "not-admitted",now)
            if state=="draining":
                self._event(c,tenant,id,"draining",now)
            return self._result(self._row(c,tenant,id))

    def allocated_unready(self,tenant,id,*,instance,now):
        """Track a partially provisioned or unusable allocation for cleanup."""
        label(instance); integer(now,0,MAX_TIME)
        with self.store.tx() as c:
            r=self._row(c,tenant,id)
            if r['state'] in ('draining','terminating','terminated') and r['instance']==instance and r['pool'] is None:
                return self._result(r)
            if r['state']!='pending':
                raise ValueError('not pending')
            c.execute("UPDATE burst_intent SET instance=?,state='draining',updated=? WHERE tenant=? AND id=?",(instance,now,tenant,id))
            self._event(c,tenant,id,"unusable",now)
            self._event(c,tenant,id,"draining",now)
            return self._result(self._row(c,tenant,id))

    def failed(self,tenant,id,*,confirmed_no_allocation,now):
        if confirmed_no_allocation is not True:
            raise ValueError('provider must confirm no allocation exists')
        integer(now,0,MAX_TIME)
        with self.store.tx() as c:
            r=self._row(c,tenant,id)
            if r['state']=='failed':
                return self._result(r)
            if r['state']!='pending':
                raise ValueError('not pending')
            c.execute("UPDATE burst_intent SET state='failed',updated=? WHERE tenant=? AND id=?",(now,tenant,id))
            self._event(c,tenant,id,"failed",now)
            return self._result(self._row(c,tenant,id))

    def drain(self,tenant,id,*,now,notice_deadline=None):
        integer(now,0,MAX_TIME)
        if notice_deadline is not None:
            integer(notice_deadline,now,MAX_TIME)
        with self.store.tx() as c:
            r=self._row(c,tenant,id)
            if r['state'] not in ('ready','draining'):
                raise ValueError('not drainable')
            old=r['notice_deadline']
            if old is not None:
                notice_deadline=old if notice_deadline is None else min(old,notice_deadline)
            if r['pool'] is not None:
                c.execute('INSERT OR IGNORE INTO federation_pool_fence VALUES (?,?)',(r['cluster'],r['pool']))
            c.execute("""UPDATE burst_intent SET state='draining',updated=?,notice_deadline=?
                WHERE tenant=? AND id=?""",(now,notice_deadline,tenant,id))
            self._event(c,tenant,id,"draining",now)
            return self._result(self._row(c,tenant,id))

    def interrupt(self,tenant,id,*,incident,observed,now):
        """Atomically persist an interruption fence and recovery incident."""
        incident=label(incident)
        integer(now,0,MAX_TIME);integer(observed,0,now)
        with self.store.tx() as c:
            r=self._row(c,tenant,id)
            if r['state'] not in ('ready','draining') or r['pool'] is None:
                raise ValueError('registered drainable allocation required')
            cluster,pool=r['cluster'],r['pool']
            active=c.execute('SELECT incident FROM federation_quarantine WHERE cluster=? AND pool=? AND cleared IS NULL',
                             (cluster,pool)).fetchone()
            if active:
                incident=active['incident']
            else:
                old=c.execute('SELECT incident FROM federation_quarantine WHERE cluster=? AND pool=? AND incident=?',
                              (cluster,pool,incident)).fetchone()
                if old:
                    raise ValueError('previously cleared interruption replay')
                c.execute('INSERT INTO federation_quarantine VALUES (?,?,?,?,?,NULL)',(cluster,pool,incident,'maintenance',observed))
            c.execute('INSERT OR IGNORE INTO federation_pool_fence VALUES (?,?)',(cluster,pool))
            c.execute("UPDATE burst_intent SET state='draining',updated=? WHERE tenant=? AND id=?",(now,tenant,id))
            self._event(c,tenant,id,"notice",now)
            self._event(c,tenant,id,"draining",now)
            return incident

    def drained(self,tenant,id,*,confirmed_no_workloads,now):
        if confirmed_no_workloads is not True:
            raise ValueError('workload drain must be independently confirmed')
        integer(now,0,MAX_TIME)
        with self.store.tx() as c:
            r=self._row(c,tenant,id)
            if r['state']=='terminating':
                return self._result(r)
            if r['state']!='draining':
                raise ValueError('not draining')
            if c.execute("""SELECT 1 FROM federation_hold WHERE cluster=? AND pool=?
                AND state='held' AND end>? LIMIT 1""",(r['cluster'],r['pool'],now)).fetchone():
                raise ValueError('unexpired reservation prevents termination')
            c.execute("UPDATE burst_intent SET state='terminating',updated=? WHERE tenant=? AND id=?",(now,tenant,id))
            return self._result(self._row(c,tenant,id))

    def terminated(self,tenant,id,*,instance,confirmed_absent,now):
        if confirmed_absent is not True:
            raise ValueError('provider must confirm resource absence')
        label(instance); integer(now,0,MAX_TIME)
        with self.store.tx() as c:
            r=self._row(c,tenant,id)
            if r['instance']!=instance or r['state'] not in ('terminating','terminated'):
                raise ValueError('invalid termination')
            if r['state']!='terminated':
                c.execute("UPDATE burst_intent SET state='terminated',updated=? WHERE tenant=? AND id=?",(now,tenant,id))
                self._event(c,tenant,id,"terminated",now)
            return self._result(self._row(c,tenant,id))

    def reclaim(self,*,now):
        """Fence expired ready intents, without issuing destructive commands."""
        integer(now,0,MAX_TIME)
        with self.store.tx() as c:
            reclaimed=[]
            for r in c.execute("SELECT * FROM burst_intent WHERE state='ready'").fetchall():
                standby=c.execute('SELECT target FROM federation_standby WHERE cluster=? AND pool=?',
                                  (r['cluster'],r['pool'])).fetchone()
                invalid=bool(standby and standby['target'] is None and not self._standby_valid(c,r['tenant'],r['id'],now))
                if json.loads(r['request'])['end'] > now and not invalid:
                    continue
                c.execute('INSERT OR IGNORE INTO federation_pool_fence VALUES (?,?)',(r['cluster'],r['pool']))
                c.execute("UPDATE burst_intent SET state='draining',updated=? WHERE tenant=? AND id=?",(now,r['tenant'],r['id']))
                self._event(c,r["tenant"],r["id"],"draining",now)
                reclaimed.append(self._result(self._row(c,r['tenant'],r['id'])))
            return reclaimed
