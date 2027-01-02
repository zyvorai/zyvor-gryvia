"""Federated whole-accelerator admission ledger (not a workload scheduler).

All pools must be disjoint, exclusively managed by this ledger. Observations
describe total capacity, not free capacity after subtracting ledger holds.
"""
import json
from capacity import integer
from placement import RESOURCE

MAX_TIME = 10**12
MAX_WINDOW = 86400 * 365


def label(value):
    if not isinstance(value, str) or not 1 <= len(value) <= 128 or not all(
        c.isascii() and (c.isalnum() or c in '-_.') for c in value
    ):
        raise ValueError('invalid identifier')
    return value


def labels(values, *, nonempty=False):
    if not isinstance(values, list) or len(values) > 128 or (nonempty and not values):
        raise ValueError('invalid identifier list')
    return sorted(set(map(label, values)))


def peak(rows, start, end):
    events = {}
    for row in rows:
        a, b = max(start, row['start']), min(end, row['end'])
        if a < b:
            events[a] = events.get(a, 0) + row['count']
            events[b] = events.get(b, 0) - row['count']
    used = maximum = 0
    for _, delta in sorted(events.items()):
        used += delta
        maximum = max(maximum, used)
    return maximum


class FederatedCapacity:
    def __init__(self, store):
        self.store = store
        with store.tx() as c:
            c.execute("""CREATE TABLE IF NOT EXISTS federation_pool(
                cluster TEXT NOT NULL, pool TEXT NOT NULL, region TEXT NOT NULL,
                provider TEXT NOT NULL, resource TEXT NOT NULL, sku TEXT NOT NULL,
                count INTEGER NOT NULL, memory INTEGER NOT NULL, rate INTEGER NOT NULL,
                observed INTEGER NOT NULL, ready INTEGER NOT NULL, datasets TEXT NOT NULL,
                PRIMARY KEY(cluster,pool))""")
            c.execute("""CREATE TABLE IF NOT EXISTS federation_policy(
                tenant TEXT PRIMARY KEY, gpu_limit INTEGER NOT NULL, regions TEXT NOT NULL)""")
            c.execute("""CREATE TABLE IF NOT EXISTS federation_hold(
                tenant TEXT NOT NULL REFERENCES federation_policy(tenant), id TEXT NOT NULL,
                cluster TEXT NOT NULL, pool TEXT NOT NULL, count INTEGER NOT NULL,
                start INTEGER NOT NULL, end INTEGER NOT NULL, request TEXT NOT NULL,
                rate INTEGER NOT NULL, state TEXT NOT NULL,
                PRIMARY KEY(tenant,id), FOREIGN KEY(cluster,pool)
                REFERENCES federation_pool(cluster,pool))""")
            c.execute('CREATE TABLE IF NOT EXISTS federation_pool_scope(cluster TEXT NOT NULL, pool TEXT NOT NULL, tenant TEXT NOT NULL, end INTEGER NOT NULL, PRIMARY KEY(cluster,pool), FOREIGN KEY(cluster,pool) REFERENCES federation_pool(cluster,pool))')
            c.execute("""CREATE TABLE IF NOT EXISTS federation_standby(
                cluster TEXT NOT NULL,pool TEXT NOT NULL,tenant TEXT NOT NULL,source TEXT NOT NULL,target TEXT,
                PRIMARY KEY(cluster,pool),UNIQUE(tenant,source),
                FOREIGN KEY(cluster,pool) REFERENCES federation_pool(cluster,pool),
                FOREIGN KEY(tenant,source) REFERENCES federation_hold(tenant,id))""")
            c.execute('CREATE TABLE IF NOT EXISTS federation_pool_fence(cluster TEXT NOT NULL, pool TEXT NOT NULL, PRIMARY KEY(cluster,pool), FOREIGN KEY(cluster,pool) REFERENCES federation_pool(cluster,pool))')
            c.execute('''CREATE TABLE IF NOT EXISTS federation_quarantine(
                cluster TEXT NOT NULL,pool TEXT NOT NULL,incident TEXT NOT NULL,
                reason TEXT NOT NULL,observed INTEGER NOT NULL,cleared INTEGER,
                PRIMARY KEY(cluster,pool,incident),
                FOREIGN KEY(cluster,pool) REFERENCES federation_pool(cluster,pool))''')
            c.execute('''CREATE UNIQUE INDEX IF NOT EXISTS federation_active_quarantine
                ON federation_quarantine(cluster,pool) WHERE cleared IS NULL''')
            c.execute('''CREATE TABLE IF NOT EXISTS workload_node(
                cluster TEXT NOT NULL,pool TEXT NOT NULL,node TEXT NOT NULL,
                PRIMARY KEY(cluster,pool),UNIQUE(cluster,node),
                FOREIGN KEY(cluster,pool) REFERENCES federation_pool(cluster,pool))''')
            c.execute('''CREATE TABLE IF NOT EXISTS workload_node_identity(
                cluster TEXT NOT NULL,pool TEXT NOT NULL,node_uid TEXT NOT NULL,provider_id TEXT NOT NULL,
                PRIMARY KEY(cluster,pool),UNIQUE(cluster,node_uid),UNIQUE(cluster,provider_id),
                FOREIGN KEY(cluster,pool) REFERENCES workload_node(cluster,pool))''')
            c.execute('CREATE INDEX IF NOT EXISTS federation_pool_window ON federation_hold(cluster,pool,state,start,end)')
            c.execute('CREATE INDEX IF NOT EXISTS federation_tenant_window ON federation_hold(tenant,state,start,end)')
            c.execute("""CREATE TABLE IF NOT EXISTS gang_order(
                tenant TEXT NOT NULL REFERENCES federation_policy(tenant),id TEXT NOT NULL,
                spec TEXT NOT NULL,count INTEGER NOT NULL,charge TEXT NOT NULL,
                state TEXT NOT NULL,launch_until INTEGER NOT NULL,price_at INTEGER NOT NULL,
                quota_at INTEGER NOT NULL,supply_at INTEGER NOT NULL,reason TEXT,
                PRIMARY KEY(tenant,id))""")
            c.execute("""CREATE TABLE IF NOT EXISTS gang_pool(
                cluster TEXT NOT NULL,pool TEXT NOT NULL,tenant TEXT NOT NULL,gang TEXT NOT NULL,
                hold TEXT NOT NULL,PRIMARY KEY(cluster,pool),UNIQUE(tenant,hold),
                FOREIGN KEY(cluster,pool) REFERENCES federation_pool(cluster,pool),
                FOREIGN KEY(tenant,gang) REFERENCES gang_order(tenant,id))""")

    def policy(self, tenant, gpu_limit, regions):
        # Policy is provisioned once; shrinking or changing sovereignty of an
        # active tenant requires explicit administrative migration.
        with self.store.tx() as c:
            c.execute('INSERT INTO federation_policy VALUES (?,?,?)',
                      (label(tenant), integer(gpu_limit), json.dumps(labels(regions, nonempty=True))))

    def observe(self, cluster, pool, region, provider, resource, sku, count,
                memory, rate, observed, ready, datasets, now):
        cluster, pool, region, provider, sku = map(label, (cluster,pool,region,provider,sku))
        if not isinstance(resource, str) or not RESOURCE.fullmatch(resource):
            raise ValueError('unsupported resource')
        integer(count, 0); integer(memory); integer(rate, 0)
        integer(now, 0, MAX_TIME); integer(observed, 0, now)
        if type(ready) is not bool:
            raise ValueError('invalid readiness')
        datasets = json.dumps(labels(datasets))
        record = (cluster,pool,region,provider,resource,sku,count,memory,rate,observed,int(ready),datasets)
        with self.store.tx() as c:
            self._observe(c, record)

    @staticmethod
    def _observe(c, record):
        cluster, pool, _, _, _, _, _, memory, _, observed, _, _ = record
        old = c.execute('SELECT * FROM federation_pool WHERE cluster=? AND pool=?',(cluster,pool)).fetchone()
        if old:
            if tuple(old)[:6] != record[:6] or old['memory'] != memory:
                raise ValueError('pool identity cannot change')
            if observed < old['observed'] or (observed == old['observed'] and tuple(old) != record):
                raise ValueError('stale or conflicting observation')
        c.execute("""INSERT INTO federation_pool VALUES (?,?,?,?,?,?,?,?,?,?,?,?)
            ON CONFLICT(cluster,pool) DO UPDATE SET count=excluded.count,
            rate=excluded.rate,observed=excluded.observed,ready=excluded.ready,
            datasets=excluded.datasets""", record)

    @staticmethod
    def blocked(c,cluster,pool):
        return bool(c.execute('SELECT 1 FROM federation_pool_fence WHERE cluster=? AND pool=?',(cluster,pool)).fetchone()
                    or c.execute('SELECT 1 FROM federation_quarantine WHERE cluster=? AND pool=? AND cleared IS NULL',
                                 (cluster,pool)).fetchone()
                    or c.execute("""SELECT 1 FROM gang_pool g JOIN gang_order o ON o.tenant=g.tenant AND o.id=g.gang
                        WHERE g.cluster=? AND g.pool=? AND (o.state<>'reserved' OR EXISTS (
                        SELECT 1 FROM gang_pool m LEFT JOIN federation_pool_fence f ON f.cluster=m.cluster AND f.pool=m.pool
                        LEFT JOIN federation_quarantine q ON q.cluster=m.cluster AND q.pool=m.pool AND q.cleared IS NULL
                        WHERE m.tenant=g.tenant AND m.gang=g.gang AND (f.cluster IS NOT NULL OR q.cluster IS NOT NULL)))""",(cluster,pool)).fetchone())

    @staticmethod
    def _request(resource, sku, count, memory, start, end, max_charge, regions,
                 datasets, exclude_clusters):
        if not isinstance(resource, str) or not RESOURCE.fullmatch(resource):
            raise ValueError('unsupported resource')
        integer(count); integer(memory); integer(start, 0, MAX_TIME)
        integer(end, start+1, min(start+MAX_WINDOW, MAX_TIME))
        integer(max_charge, 0, 10**30)
        return dict(resource=resource, sku=label(sku), count=count, memory=memory,
                    start=start, end=end, max_charge=max_charge, regions=labels(regions),
                    datasets=labels(datasets), exclude_clusters=labels(exclude_clusters))

    @staticmethod
    def _result(row):
        result = dict(row)
        result['request'] = json.loads(result['request'])
        result['charge_microcurrency'] = result['rate'] * result['count'] * (result['end']-result['start'])
        return result

    def _plan(self, c, tenant, req, now, max_age, *, hypothetical_release=None, recovery_source=None):
        q = c.execute('SELECT * FROM federation_policy WHERE tenant=?',(tenant,)).fetchone()
        if not q:
            raise ValueError('unknown federation tenant')
        if req['start'] < now:
            raise ValueError('reservation must start in the future or now')
        start, end, count = req['start'], req['end'], req['count']
        regions = set(json.loads(q['regions']))
        if req['regions']:
            regions &= set(req['regions'])
        held = c.execute("""SELECT count,start,end FROM federation_hold
            WHERE tenant=? AND state='held' AND start<? AND end>? AND (? IS NULL OR id<>?)""",
                         (tenant,end,start,hypothetical_release,hypothetical_release))
        # Incomplete gangs reserve tenant headroom before any node is admitted.
        pending_gangs=c.execute("SELECT COALESCE(SUM(count),0) FROM gang_order WHERE tenant=? AND state IN ('provisioning','aborting')",(tenant,)).fetchone()[0]
        quota_remaining = max(0,q['gpu_limit']-peak(held,start,end)-pending_gangs)
        if count > quota_remaining:
            return dict(candidates=[], reason='tenant_quota', quota_remaining=quota_remaining)
        candidates = []
        max_eligible_capacity = 0
        # No aggregation across pools or clusters: the entire gang belongs
        # to one pool. No assumptions about fabric topology inside that pool.
        for p in c.execute('''SELECT p.* FROM federation_pool p
            WHERE NOT EXISTS (SELECT 1 FROM gang_pool g WHERE g.cluster=p.cluster AND g.pool=p.pool)
            AND NOT EXISTS (SELECT 1 FROM federation_pool_fence f WHERE f.cluster=p.cluster AND f.pool=p.pool)
            AND NOT EXISTS (SELECT 1 FROM federation_quarantine q WHERE q.cluster=p.cluster AND q.pool=p.pool AND q.cleared IS NULL)
            AND NOT EXISTS (SELECT 1 FROM federation_pool_scope s WHERE s.cluster=p.cluster AND s.pool=p.pool
                AND (s.tenant<>? OR s.end<?))
            AND NOT EXISTS (SELECT 1 FROM federation_standby s WHERE s.cluster=p.cluster AND s.pool=p.pool
                AND s.target IS NULL AND (? IS NULL OR s.tenant<>? OR s.source<>?))
            ORDER BY p.cluster,p.pool''',(tenant,end,recovery_source,tenant,recovery_source)).fetchall():
            if (p['region'] not in regions or p['cluster'] in req['exclude_clusters']
                    or p['resource'] != req['resource'] or p['sku'] != req['sku']
                    or p['memory'] < req['memory'] or not p['ready']
                    or not 0 <= now-p['observed'] <= max_age
                    or not set(req['datasets']).issubset(json.loads(p['datasets']))):
                continue
            held = c.execute("""SELECT count,start,end FROM federation_hold
                WHERE cluster=? AND pool=? AND state='held' AND start<? AND end>?""",
                             (p['cluster'],p['pool'],end,start))
            free = max(0,p['count']-peak(held,start,end))
            charge = p['rate']*count*(end-start)
            if charge <= req['max_charge']:
                max_eligible_capacity = max(max_eligible_capacity, free)
            if free >= count and charge <= req['max_charge']:
                candidates.append(dict(cluster=p['cluster'],pool=p['pool'],region=p['region'],
                    provider=p['provider'],rate=p['rate'],available=free,charge_microcurrency=charge))
        candidates.sort(key=lambda x:(x['charge_microcurrency'],x['available']-count,x['cluster'],x['pool']))
        return dict(candidates=candidates, reason=None if candidates else 'no_eligible_capacity',
                    quota_remaining=quota_remaining,max_eligible_capacity=max_eligible_capacity)

    def plan(self, tenant, *, now, max_age=30, **request):
        integer(now,0,MAX_TIME); integer(max_age,1,300)
        req = self._request(**request)
        with self.store.tx() as c:
            return self._plan(c,label(tenant),req,now,max_age)

    def reserve(self, tenant, id, *, now, max_age=30, **request):
        tenant, id = label(tenant), label(id)
        integer(now,0,MAX_TIME); integer(max_age,1,300)
        req = self._request(**request)
        canonical = json.dumps(req,sort_keys=True,separators=(',',':'))
        with self.store.tx() as c:
            old = c.execute('SELECT * FROM federation_hold WHERE tenant=? AND id=?',(tenant,id)).fetchone()
            if old:
                if old['request'] != canonical:
                    raise ValueError('idempotency conflict')
                return self._result(old)
            result = self._plan(c,tenant,req,now,max_age)
            if not result['candidates']:
                raise ValueError(result['reason'])
            chosen = result['candidates'][0]
            c.execute('INSERT INTO federation_hold VALUES (?,?,?,?,?,?,?,?,?,?)',
                      (tenant,id,chosen['cluster'],chosen['pool'],req['count'],req['start'],req['end'],
                       canonical,chosen['rate'],'held'))
            return self._result(c.execute('SELECT * FROM federation_hold WHERE tenant=? AND id=?',(tenant,id)).fetchone())

    def get(self, tenant, id):
        with self.store.tx() as c:
            row = c.execute('SELECT * FROM federation_hold WHERE tenant=? AND id=?',(label(tenant),label(id))).fetchone()
            if not row:
                raise ValueError('unknown reservation')
            return self._result(row)

    def cancel(self, tenant, id, *, now):
        # Never release an active hold: the external scheduler might still
        # be running the workload. Only unstarted holds can be cancelled.
        integer(now,0,MAX_TIME)
        with self.store.tx() as c:
            row = c.execute('SELECT * FROM federation_hold WHERE tenant=? AND id=?',(label(tenant),label(id))).fetchone()
            if not row:
                raise ValueError('unknown reservation')
            if c.execute('SELECT 1 FROM gang_pool WHERE tenant=? AND hold=?',(tenant,id)).fetchone():
                raise ValueError('cancel gang reservation through gang controller')
            if row['state'] == 'held':
                if now >= row['start']:
                    raise ValueError('reservation already started')
                c.execute("UPDATE federation_hold SET state='cancelled' WHERE tenant=? AND id=?",(tenant,id))
            return self._result(c.execute('SELECT * FROM federation_hold WHERE tenant=? AND id=?',(tenant,id)).fetchone())
