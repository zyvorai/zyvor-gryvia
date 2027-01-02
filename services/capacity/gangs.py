"""Coordinated homogeneous multi-node capacity reservations on one cluster."""
import argparse
import hashlib
import json
from pathlib import Path
import sys
import time

from bursting import canonical
from capacity import Capacity, integer
from federated import MAX_TIME, label, peak
from procurement import Procurement
from workload_binding import WorkloadBinding


def ident(kind,tenant,gang,ordinal):
    return kind+'-'+hashlib.sha256(canonical([tenant,gang,ordinal]).encode()).hexdigest()


class Gangs:
    def __init__(self,store):
        self.store=store
        WorkloadBinding(store)
        self.procurement=Procurement(store)
        self.b=self.procurement.b
        self.supply=self.procurement.supply
        with store.tx() as c:
            c.execute("""CREATE TABLE IF NOT EXISTS gang_topology(
                tenant TEXT NOT NULL,gang TEXT NOT NULL,observed INTEGER NOT NULL,
                members TEXT NOT NULL,reference TEXT NOT NULL,PRIMARY KEY(tenant,gang),
                FOREIGN KEY(tenant,gang) REFERENCES gang_order(tenant,id))""")

    @staticmethod
    def _order(c,tenant,gang):
        row=c.execute('SELECT * FROM gang_order WHERE tenant=? AND id=?',(tenant,gang)).fetchone()
        if not row: raise ValueError('unknown gang')
        return row

    @staticmethod
    def _members(c,tenant,gang):
        return c.execute("""SELECT m.*,b.state,b.offer,b.count,b.instance,b.cluster,b.pool,
            p.observed,p.ready,p.count AS inventory_count,p.datasets,p.rate,p.memory,
            i.node_uid,i.provider_id,n.node
            FROM gang_member m JOIN burst_intent b ON b.tenant=m.tenant AND b.id=m.intent
            LEFT JOIN federation_pool p ON p.cluster=b.cluster AND p.pool=b.pool
            LEFT JOIN workload_node_identity i ON i.cluster=b.cluster AND i.pool=b.pool
            LEFT JOIN workload_node n ON n.cluster=b.cluster AND n.pool=b.pool
            WHERE m.tenant=? AND m.gang=? ORDER BY m.ordinal""",(tenant,gang)).fetchall()

    def create(self,tenant,gang,*,offer,cluster,nodes,request,now,max_age=300,min_samples=3,launch_window=30):
        tenant,gang,offer,cluster=map(label,(tenant,gang,offer,cluster))
        integer(nodes,2,64);integer(now,0,MAX_TIME);integer(max_age,1,3600)
        integer(min_samples,3,12);integer(launch_window,1,max_age)
        req=self.b._request(**request)
        spec=dict(offer=offer,cluster=cluster,nodes=nodes,request=req,max_age=max_age,
                  min_samples=min_samples,launch_window=launch_window)
        with self.store.tx() as c:
            old=c.execute('SELECT * FROM gang_order WHERE tenant=? AND id=?',(tenant,gang)).fetchone()
            if old:
                if old['spec']!=canonical(spec): raise ValueError('gang idempotency conflict')
                return self._result(c,old)
            catalog,shape=self.supply._pin(c,offer)
            # Azure's current adapter pins a dedicated NIC per offer;
            # repeating the same offer could attach the same NIC twice.
            if catalog['provider'] not in ('aws','gcp'):
                raise ValueError('repeated single-offer gang requires AWS or GCP')
            if req['count']!=nodes*shape['gpu_count'] or cluster in req['exclude_clusters']:
                raise ValueError('exact homogeneous gang required')
            limit=c.execute('SELECT * FROM procurement_limit WHERE tenant=?',(tenant,)).fetchone()
            if not limit: raise ValueError('procurement limit required')
            p=c.execute("""SELECT a.charge,b.count,b.state FROM procurement_attempt a JOIN burst_intent b
                ON b.tenant=a.tenant AND b.id=a.intent WHERE a.tenant=?""",(tenant,)).fetchall()
            g=c.execute('SELECT charge,count,state FROM gang_order WHERE tenant=?',(tenant,)).fetchall()
            spent=sum(int(r['charge']) for r in p)+sum(int(r['charge']) for r in g)
            active=sum(r['count'] for r in p if r['state'] not in ('failed','terminated'))+sum(r['count'] for r in g if r['state']!='closed')
            if active+req['count']>limit['max_gpus']: raise ValueError('procurement GPU ceiling')
            choices=self.b._forecast(c,tenant,req,now)['offers']
            choice=next((o for o in choices if o['offer']==offer),None)
            if not choice: raise ValueError('gang not eligible under burst policy')
            lead=choice['ready_by']-now
            if lead>max_age: raise ValueError('lead exceeds forecast window')
            price=c.execute('SELECT * FROM cloud_price WHERE offer=? AND observed BETWEEN ? AND ? ORDER BY observed DESC LIMIT 1',
                            (offer,max(0,now-max_age),now)).fetchone()
            if not price: raise ValueError('fresh price required')
            evidence=self.supply._forecast(c,offer,now,max_age,lead,min_samples)
            if evidence['reason'] or evidence['forecast_instances']<nodes: raise ValueError('insufficient forecast supply')
            quota=c.execute('SELECT * FROM supply_quota WHERE offer=? AND observed=?',(offer,evidence['quota_observed'])).fetchone()
            if self.procurement._pending_quota(c,shape,json.loads(quota['quotas']),quota['observed'])<nodes:
                raise ValueError('shared quota insufficient')
            pending=c.execute("""SELECT COALESCE(SUM(count),0) FROM burst_intent WHERE offer=?
                AND (state IN ('pending','draining','terminating') OR (state='ready' AND updated>=?))""",
                (offer,evidence['supply_observed'])).fetchone()[0]
            if (pending+shape['gpu_count']-1)//shape['gpu_count']+nodes>evidence['forecast_instances']:
                raise ValueError('pending allocation exceeds supply')
            # Compute per-node charge before multiplication; adapters create
            # one exact VM per member, not a partial multi-node request.
            per=max(catalog['rate']*shape['gpu_count'],price['instance_rate'])*(req['end']-now)
            charge=per*nodes
            if charge>min(req['max_charge'],int(limit['charge'])-spent):
                raise ValueError('gang estimate budget insufficient')
            oldest=c.execute("""SELECT MIN(observed) FROM (SELECT observed FROM supply_attestation
                WHERE offer=? AND observed BETWEEN ? AND ? ORDER BY observed DESC LIMIT 12)""",
                (offer,max(0,now-max_age),now)).fetchone()[0]
            valid=min(now+launch_window,req['start']-lead,price['observed']+max_age,quota['observed']+max_age,
                      oldest+max_age,evidence['supply_observed']+evidence['sample_span']-lead)
            if valid<now: raise ValueError('gang launch window elapsed')
            # A falling supply trend can make a later launch infeasible even
            # within the observation span. Do not extend authorization past
            # the original decision if the end-of-window projection fails.
            future=self.supply._forecast(c,offer,now,max_age,lead+valid-now,min_samples)
            if future['reason'] or future['forecast_instances']<nodes+(pending+shape['gpu_count']-1)//shape['gpu_count']:
                valid=now
            c.execute('INSERT INTO gang_order VALUES (?,?,?,?,?,?,?,?,?,?,NULL)',
                      (tenant,gang,canonical(spec),req['count'],str(charge),'provisioning',valid,
                       price['observed'],quota['observed'],evidence['supply_observed']))
            child=dict(req,count=shape['gpu_count'],max_charge=per)
            for ordinal in range(nodes):
                intent=ident('gangvm',tenant,gang,ordinal);hold=ident('ganghold',tenant,gang,ordinal)
                c.execute("""INSERT INTO burst_intent(tenant,id,offer,request,count,state,created,updated,estimate)
                    VALUES (?,?,?,?,?,'pending',?,?,?)""",(tenant,intent,offer,canonical(child),child['count'],now,now,str(per)))
                self.b._event(c,tenant,intent,'requested',now)
                c.execute('INSERT INTO gang_member VALUES (?,?,?,?,?)',(tenant,gang,ordinal,intent,hold))
            return self._result(c,self._order(c,tenant,gang))

    def topology(self,tenant,gang,*,observed,members,reference,now):
        tenant,gang,reference=map(label,(tenant,gang,reference))
        integer(now,0,MAX_TIME);integer(observed,max(0,now-30),now)
        if not isinstance(members,list) or len(members)>64 or any(not isinstance(x,str) or len(x)>512 for x in members):
            raise ValueError('invalid topology member identities')
        with self.store.tx() as c:
            order=self._order(c,tenant,gang)
            rows=self._members(c,tenant,gang)
            expected=[r['provider_id'] for r in rows]
            if order['state']!='provisioning' or any(r['state']!='ready' or r['provider_id'] is None for r in rows) or sorted(members)!=sorted(expected):
                raise ValueError('topology must attest exact ready member identities')
            encoded=canonical(sorted(members))
            old=c.execute('SELECT observed,members,reference FROM gang_topology WHERE tenant=? AND gang=?',(tenant,gang)).fetchone()
            if old and observed<=old['observed']:
                if tuple(old)==(observed,encoded,reference): return
                raise ValueError('stale or conflicting topology evidence')
            c.execute("""INSERT INTO gang_topology VALUES (?,?,?,?,?) ON CONFLICT(tenant,gang)
                DO UPDATE SET observed=excluded.observed,members=excluded.members,reference=excluded.reference""",
                (tenant,gang,observed,encoded,reference))

    @staticmethod
    def _fenced(c,r):
        return bool(c.execute('SELECT 1 FROM federation_pool_fence WHERE cluster=? AND pool=?',(r['cluster'],r['pool'])).fetchone()
                    or c.execute('SELECT 1 FROM federation_quarantine WHERE cluster=? AND pool=? AND cleared IS NULL',(r['cluster'],r['pool'])).fetchone())

    def _abort(self,c,order,rows,now,reason):
        tenant,gang=order['tenant'],order['id']
        c.execute("UPDATE gang_order SET state='aborting',reason=COALESCE(reason,?) WHERE tenant=? AND id=?",(reason,tenant,gang))
        for r in rows:
            # Unstarted reservations can be cancelled together; active holds
            # are retained until normal expiration and verified drain.
            c.execute("UPDATE federation_hold SET state='cancelled' WHERE tenant=? AND id=? AND state='held' AND start>?",
                      (tenant,r['hold'],now))
            if r['state']=='ready':
                c.execute('INSERT OR IGNORE INTO federation_pool_fence VALUES (?,?)',(r['cluster'],r['pool']))
                c.execute("UPDATE burst_intent SET state='draining',updated=? WHERE tenant=? AND id=?",(now,tenant,r['intent']))
                self.b._event(c,tenant,r['intent'],'draining',now)
        if all(r['state'] in ('failed','terminated') for r in rows):
            c.execute("UPDATE gang_order SET state='closed' WHERE tenant=? AND id=?",(tenant,gang))

    def _admit(self,c,order,rows,now):
        tenant,gang=order['tenant'],order['id'];spec=json.loads(order['spec']);req=spec['request']
        # All pools must still have the exact private mapping, independent
        # topology attestation, current inventory and unique node identity.
        if any(r['cluster']!=spec['cluster'] or r['state']!='ready' or not r['node_uid'] or not r['provider_id']
               or not r['node'] or not r['ready'] or not 0<=now-r['observed']<=30 or r['inventory_count']<r['count']
               or r['memory']<req['memory'] or not set(req['datasets']).issubset(json.loads(r['datasets']))
               or self._fenced(c,r) for r in rows):
            return False
        if len({r['node_uid'] for r in rows})!=len(rows) or len({r['provider_id'] for r in rows})!=len(rows):
            return False
        topology=c.execute('SELECT * FROM gang_topology WHERE tenant=? AND gang=?',(tenant,gang)).fetchone()
        if not topology or not 0<=now-topology['observed']<=30 or json.loads(topology['members'])!=sorted(r['provider_id'] for r in rows):
            return False
        if not c.execute('SELECT 1 FROM workload_namespace WHERE tenant=? AND cluster=?',(tenant,spec['cluster'])).fetchone():
            return False
        held=c.execute("SELECT count,start,end FROM federation_hold WHERE tenant=? AND state='held' AND start<? AND end>?",
                       (tenant,req['end'],req['start'])).fetchall()
        other=c.execute("SELECT COALESCE(SUM(count),0) FROM gang_order WHERE tenant=? AND id<>? AND state IN ('provisioning','aborting')",(tenant,gang)).fetchone()[0]
        limit=c.execute('SELECT gpu_limit FROM federation_policy WHERE tenant=?',(tenant,)).fetchone()[0]
        ordinary=c.execute("""SELECT COALESCE(SUM(count),0) FROM burst_intent b WHERE b.tenant=?
            AND b.state IN ('pending','draining','terminating') AND NOT EXISTS
            (SELECT 1 FROM gang_member m WHERE m.tenant=b.tenant AND m.intent=b.id)""",(tenant,)).fetchone()[0]
        if peak(held,req['start'],req['end'])+other+ordinary+order['count']>limit: return False
        if sum(r['rate']*r['count']*(req['end']-req['start']) for r in rows)>int(order['charge']): return False
        for r in rows:
            child={k:v for k,v in req.items() if k!='allow_spot'}
            child.update(count=r['count'],max_charge=r['rate']*r['count']*(req['end']-req['start']))
            c.execute('INSERT INTO federation_hold VALUES (?,?,?,?,?,?,?,?,?,?)',
                      (tenant,r['hold'],r['cluster'],r['pool'],r['count'],req['start'],req['end'],canonical(child),r['rate'],'held'))
        c.execute("UPDATE gang_order SET state='reserved' WHERE tenant=? AND id=?",(tenant,gang))
        return True

    def tick(self,tenant,gang,*,now):
        tenant,gang=label(tenant),label(gang);integer(now,0,MAX_TIME)
        with self.store.tx() as c:
            order=self._order(c,tenant,gang);rows=self._members(c,tenant,gang)
            spec=json.loads(order['spec']);req=spec['request']
            bad=any(r['state'] in ('failed','draining','terminating','terminated') or
                    (r['state']=='ready' and (r['cluster']!=spec['cluster'] or self._fenced(c,r))) for r in rows)
            retired=bool(c.execute('SELECT 1 FROM burst_retired_offer WHERE id=?',(spec['offer'],)).fetchone())
            if order['state']=='aborting': self._abort(c,order,rows,now,order['reason'])
            elif order['state']=='provisioning':
                if bad or retired or now>req['start']:
                    self._abort(c,order,rows,now,'member_failure_or_deadline')
                elif all(r['state']=='ready' for r in rows):
                    self._admit(c,order,rows,now)
            elif order['state']=='reserved' and (bad or now>=req['end'] or retired):
                self._abort(c,order,rows,now,'member_failure_or_expiry')
            return self._result(c,self._order(c,tenant,gang))

    def reconcile(self,*,now,limit=100,after=None):
        integer(now,0,MAX_TIME);integer(limit,1,1000)
        if after is not None and (not isinstance(after,list) or len(after)!=2):
            raise ValueError('invalid gang cursor')
        cursor=tuple(map(label,after)) if after else ('','')
        with self.store.tx() as c:
            keys=[tuple(r) for r in c.execute("""SELECT tenant,id FROM gang_order
                WHERE state<>'closed' AND (tenant,id)>(?,?) ORDER BY tenant,id LIMIT ?""",(*cursor,limit+1))]
        return dict(results=[self.tick(t,g,now=now) for t,g in keys[:limit]],
                    next_after=list(keys[limit-1]) if len(keys)>limit else None)

    def cancel(self,tenant,gang,*,now):
        tenant,gang=label(tenant),label(gang);integer(now,0,MAX_TIME)
        with self.store.tx() as c:
            order=self._order(c,tenant,gang)
            if order['state']!='closed': self._abort(c,order,self._members(c,tenant,gang),now,'cancelled')
            return self._result(c,self._order(c,tenant,gang))

    def _result(self,c,order):
        result=dict(order,charge=int(order['charge']),spec=json.loads(order['spec']))
        result['members']=[dict(r) for r in self._members(c,order['tenant'],order['id'])]
        return result

    def status(self,tenant,gang):
        with self.store.tx() as c:
            return self._result(c,self._order(c,label(tenant),label(gang)))


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--db',required=True);p.add_argument('--request',required=True)
    p.add_argument('action',choices=('create','topology','tick','reconcile','cancel','status'))
    args=p.parse_args()
    try:
        data=json.loads(Path(args.request).read_text());data.pop('now',None)
        if args.action!='status':data['now']=int(time.time())
        result=getattr(Gangs(Capacity(Path(args.db))),args.action)(**data)
        print(json.dumps(result if result is not None else {'accepted':True}))
    except Exception:
        print('gang operation rejected; inspect protected operator configuration',file=sys.stderr)
        return 1
    return 0


if __name__=='__main__': sys.exit(main())
