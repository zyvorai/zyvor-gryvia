"""Opt-in, estimate-budgeted GPU procurement and demand-triggered prewarming.

Every attempt is an ordinary burst intent. Unknown cloud outcomes keep
their allocation and spend commitments until verified reconciliation.
"""
import argparse
import hashlib
import json
from pathlib import Path
import sys
import time

from bursting import canonical
from capacity import Capacity, integer
from cloud_supply import Supply
from federated import MAX_TIME, label, labels


class Procurement:
    def __init__(self,store):
        self.store=store
        self.supply=Supply(store)
        self.b=self.supply.prices.b
        with store.tx() as c:
            c.execute("""CREATE TABLE IF NOT EXISTS procurement_demand(
                tenant TEXT NOT NULL,job TEXT NOT NULL,observed INTEGER NOT NULL,
                gpus INTEGER NOT NULL,reference TEXT NOT NULL,PRIMARY KEY(tenant,job),
                FOREIGN KEY(tenant,job) REFERENCES procurement_policy(tenant,job))""")

    def limit(self,tenant,*,max_gpus,max_charge):
        tenant=label(tenant);integer(max_gpus,1,100000);integer(max_charge,1,10**30)
        record=(tenant,max_gpus,str(max_charge))
        with self.store.tx() as c:
            old=c.execute('SELECT * FROM procurement_limit WHERE tenant=?',(tenant,)).fetchone()
            if old and tuple(old)!=record:
                raise ValueError('procurement limit immutable')
            c.execute('INSERT OR IGNORE INTO procurement_limit VALUES (?,?,?)',record)

    def arm(self,tenant,job,*,request,offers,activate_at,now,max_attempts=2,
            max_age=300,min_samples=3,launch_window=30,mode='scheduled',primary=None,diversity='either'):
        tenant,job=label(tenant),label(job)
        req=self.b._request(**request)
        integer(now,0,MAX_TIME);integer(activate_at,0,req['start'])
        integer(max_attempts,1,16);integer(max_age,1,3600);integer(min_samples,3,12)
        integer(launch_window,1,max_age)
        offers=labels(offers,nonempty=True)
        if mode not in ('scheduled','demand') or diversity not in ('provider','region','either'):
            raise ValueError('invalid policy mode or diversity')
        if primary is not None:
            primary=label(primary)
        spec=dict(request=req,offers=offers,activate_at=activate_at,max_attempts=max_attempts,
                  max_age=max_age,min_samples=min_samples,launch_window=launch_window,mode=mode,
                  primary=primary,diversity=diversity)
        with self.store.tx() as c:
            old=c.execute('SELECT spec FROM procurement_policy WHERE tenant=? AND job=?',(tenant,job)).fetchone()
            if old:
                if old['spec']!=canonical(spec): raise ValueError('procurement policy immutable')
                return
            if activate_at<now:
                raise ValueError('activation cannot be in the past')
            limit=c.execute('SELECT * FROM procurement_limit WHERE tenant=?',(tenant,)).fetchone()
            if not limit or req['count']>limit['max_gpus'] or req['max_charge']>int(limit['charge']):
                raise ValueError('explicit tenant estimate budget required')
            if primary and not c.execute('SELECT 1 FROM burst_offer WHERE id=?',(primary,)).fetchone():
                raise ValueError('unknown primary')
            for offer in offers:
                catalog,shape=self.supply._pin(c,offer)
                # Native adapters currently create a single VM per intent.
                if shape['gpu_count']!=req['count'] or catalog['resource']!=req['resource'] or catalog['sku']!=req['sku']:
                    raise ValueError('exact single-instance gang required')
            c.execute('INSERT INTO procurement_policy(tenant,job,spec) VALUES (?,?,?)',(tenant,job,canonical(spec)))

    def demand(self,tenant,job,*,observed,gpus,reference,now):
        tenant,job,reference=map(label,(tenant,job,reference))
        integer(now,0,MAX_TIME);integer(observed,0,now);integer(gpus,0,100000)
        with self.store.tx() as c:
            p=self._policy(c,tenant,job)
            spec=json.loads(p['spec'])
            if p['cancelled'] or spec['mode']!='demand' or now-observed>spec['max_age']:
                raise ValueError('inactive or stale demand signal')
            old=c.execute('SELECT observed,gpus,reference FROM procurement_demand WHERE tenant=? AND job=?',(tenant,job)).fetchone()
            row=(observed,gpus,reference)
            if old and observed<=old['observed']:
                if tuple(old)==row: return
                raise ValueError('stale or conflicting demand signal')
            c.execute("""INSERT INTO procurement_demand VALUES (?,?,?,?,?) ON CONFLICT(tenant,job)
                DO UPDATE SET observed=excluded.observed,gpus=excluded.gpus,reference=excluded.reference""",
                (tenant,job,*row))

    @staticmethod
    def _policy(c,tenant,job):
        p=c.execute('SELECT * FROM procurement_policy WHERE tenant=? AND job=?',(tenant,job)).fetchone()
        if not p: raise ValueError('unknown procurement policy')
        return p

    @staticmethod
    def _attempts(c,tenant,job):
        return c.execute("""SELECT a.*,b.state,b.offer,b.count,b.cluster,b.pool,
            EXISTS (SELECT 1 FROM burst_lifecycle l WHERE l.tenant=b.tenant AND l.intent=b.id AND l.event='ready') AS was_ready
            FROM procurement_attempt a JOIN burst_intent b ON b.tenant=a.tenant AND b.id=a.intent
            WHERE a.tenant=? AND a.job=? ORDER BY a.ordinal""",(tenant,job)).fetchall()

    @staticmethod
    def _pending_quota(c,spec,quota,observed):
        """Subtract uncertain in-flight requests sharing a configured quota.
        Counts may already appear in cloud usage; double subtraction is
        intentionally conservative. Unknown mappings in the provider block.
        """
        remaining={(r['scope'],r['metric']):max(0,r['limit']-r['used']) for r in quota}
        for row in c.execute("""SELECT b.offer,b.count,o.provider,p.spec FROM burst_intent b
            JOIN burst_offer o ON o.id=b.offer LEFT JOIN supply_pin p ON p.offer=b.offer
            WHERE (b.state IN ('pending','draining','terminating') OR (b.state='ready' AND b.updated>=?)) AND o.provider=?""",(observed,spec['provider'])).fetchall():
            if row['spec'] is None:
                return 0
            other=json.loads(row['spec'])
            if other['account']!=spec['account']: continue
            instances=(row['count']+other['gpu_count']-1)//other['gpu_count']
            for r in other['quotas']:
                key=(r['scope'],r['metric'])
                if key in remaining and (r['scope']=='global' or other['cloud_region']==spec['cloud_region']):
                    remaining[key]-=instances*r['per_instance']
        return min(max(0,remaining[(r['scope'],r['metric'])])//r['per_instance'] for r in quota)

    def _choose(self,c,tenant,spec,attempts,now,budget):
        req=spec['request'];max_age=spec['max_age']
        plan=self.b._forecast(c,tenant,req,now)
        exhausted={a['offer'] for a in attempts}
        primary=c.execute('SELECT * FROM burst_offer WHERE id=?',(spec['primary'],)).fetchone() if spec['primary'] else None
        candidates=[]
        for o in plan['offers']:
            offer=o['offer']
            if offer not in spec['offers'] or offer in exhausted or offer==spec['primary']:
                continue
            if primary:
                pr=o['provider']!=primary['provider'];rg=o['region']!=primary['region']
                if not {'provider':pr,'region':rg,'either':pr or rg}[spec['diversity']]: continue
            shape=self.supply._pin(c,offer)[1]
            price=c.execute("""SELECT * FROM cloud_price WHERE offer=? AND observed BETWEEN ? AND ?
                ORDER BY observed DESC LIMIT 1""",(offer,max(0,now-max_age),now)).fetchone()
            if not price or o['ready_by']-now>max_age: continue
            evidence=self.supply._forecast(c,offer,now,max_age,o['ready_by']-now,spec['min_samples'])
            if evidence['reason'] or evidence['forecast_instances']<1: continue
            quota=c.execute('SELECT * FROM supply_quota WHERE offer=? AND observed=?',(offer,evidence['quota_observed'])).fetchone()
            if self._pending_quota(c,shape,json.loads(quota['quotas']),quota['observed'])<1: continue
            # Attested supply is not a reservation, so subtract any other
            # pending or not-yet-reconciled same-offer attempts as well.
            pending=c.execute("""SELECT COALESCE(SUM(count),0) FROM burst_intent
                WHERE offer=? AND (state IN ('pending','draining','terminating') OR (state='ready' AND updated>=?))""",(offer,evidence['supply_observed'])).fetchone()[0]
            if (pending+shape['gpu_count']-1)//shape['gpu_count']>=evidence['forecast_instances']: continue
            charge=max(o['estimated_charge'],price['instance_rate']*(req['end']-now))
            if charge>budget: continue
            oldest=c.execute("""SELECT MIN(observed) FROM (SELECT observed FROM supply_attestation
                WHERE offer=? AND observed BETWEEN ? AND ? ORDER BY observed DESC LIMIT 12)""",
                (offer,max(0,now-max_age),now)).fetchone()[0]
            lead=o['ready_by']-now
            # While waiting, the forecast horizon must still remain within
            # its sample span. Freeze exact evidence versions for worker.
            valid=min(now+spec['launch_window'],req['start']-lead,price['observed']+max_age,
                      quota['observed']+max_age,oldest+max_age,
                      evidence['supply_observed']+evidence['sample_span']-lead)
            if valid<now: continue
            candidates.append(dict(o,charge=charge,launch_until=valid,price_at=price['observed'],
                quota_at=quota['observed'],supply_at=evidence['supply_observed']))
        candidates.sort(key=lambda o:(o['charge'],o['spot'],o['ready_by'],o['offer']))
        return candidates[0] if candidates else None

    def _tick_one(self,c,p,now):
        tenant,job=p['tenant'],p['job'];spec=json.loads(p['spec']);req=spec['request']
        attempts=self._attempts(c,tenant,job)
        result=dict(tenant=tenant,job=job,attempts=len(attempts))
        if p['cancelled']: return dict(result,state='cancelled')
        if attempts:
            a=attempts[-1]
            if a['state'] not in ('failed','terminated'):
                return dict(result,state=a['state'],intent=a['intent'],offer=a['offer'])
            # Never retry after an admitted allocation; recovery has its own
            # fenced checkpoint and workload-binding protocol.
            if any(a['was_ready'] for a in attempts): return dict(result,state='completed')
        if now>req['start']: return dict(result,state='expired')
        if now<spec['activate_at']: return dict(result,state='waiting',reason='activation_window')
        if len(attempts)>=spec['max_attempts']: return dict(result,state='exhausted')
        if spec['mode']=='demand':
            d=c.execute('SELECT * FROM procurement_demand WHERE tenant=? AND job=?',(tenant,job)).fetchone()
            if not d or not 0<=now-d['observed']<=spec['max_age'] or d['gpus']<req['count']:
                return dict(result,state='waiting',reason='no_fresh_demand')
        limit=c.execute('SELECT * FROM procurement_limit WHERE tenant=?',(tenant,)).fetchone()
        commitments=c.execute("""SELECT a.charge,b.count,b.state FROM procurement_attempt a
            JOIN burst_intent b ON b.tenant=a.tenant AND b.id=a.intent WHERE a.tenant=?""",(tenant,)).fetchall()
        gangs=c.execute('SELECT charge,count,state FROM gang_order WHERE tenant=?',(tenant,)).fetchall()
        used=sum(int(a['charge']) for a in commitments)+sum(int(g['charge']) for g in gangs)
        active=sum(a['count'] for a in commitments if a['state'] not in ('failed','terminated'))+sum(g['count'] for g in gangs if g['state']!='closed')
        budget=min(int(limit['charge'])-used,req['max_charge']-sum(int(a['charge']) for a in attempts))
        if budget<0 or active+req['count']>limit['max_gpus']:
            return dict(result,state='waiting',reason='commitment_limit')
        selected=self._choose(c,tenant,spec,attempts,now,budget)
        if not selected: return dict(result,state='waiting',reason='no_verified_offer_within_budget')
        ordinal=len(attempts)+1
        intent='procure-'+hashlib.sha256(canonical([tenant,job,ordinal]).encode()).hexdigest()
        c.execute("""INSERT INTO burst_intent(tenant,id,offer,request,count,state,created,updated,estimate)
            VALUES (?,?,?,?,?,'pending',?,?,?)""",
            (tenant,intent,selected['offer'],canonical(req),req['count'],now,now,str(selected['charge'])))
        self.b._event(c,tenant,intent,'requested',now)
        c.execute('INSERT INTO procurement_attempt VALUES (?,?,?,?,?,?,?,?,?)',
            (tenant,job,ordinal,intent,str(selected['charge']),selected['launch_until'],selected['price_at'],
             selected['quota_at'],selected['supply_at']))
        return dict(result,state='pending',attempts=ordinal,intent=intent,offer=selected['offer'],
                    committed_charge=selected['charge'],launch_until=selected['launch_until'])

    def tick(self,*,now,limit=100,after=None):
        integer(now,0,MAX_TIME);integer(limit,1,1000)
        cursor=('','') if after is None else tuple(map(label,after))
        if len(cursor)!=2: raise ValueError('invalid cursor')
        self.b.reclaim(now=now)
        results=[]
        with self.store.tx() as c:
            policies=c.execute("""SELECT * FROM procurement_policy WHERE (tenant,job)>(?,?)
                ORDER BY tenant,job LIMIT ?""",(*cursor,limit+1)).fetchall()
            for p in policies[:limit]:
                results.append(self._tick_one(c,p,now))
        return dict(results=results,next_after=[policies[limit-1]['tenant'],policies[limit-1]['job']] if len(policies)>limit else None)

    def cancel(self,tenant,job,*,now):
        tenant,job=label(tenant),label(job);integer(now,0,MAX_TIME)
        with self.store.tx() as c:
            self._policy(c,tenant,job)
            c.execute('UPDATE procurement_policy SET cancelled=1 WHERE tenant=? AND job=?',(tenant,job))
            for a in self._attempts(c,tenant,job):
                # Pending allocations may already exist. Worker must reconcile
                # with allow_create=False, not silently mark them absent.
                if a['state']=='ready':
                    c.execute('INSERT OR IGNORE INTO federation_pool_fence VALUES (?,?)',(a['cluster'],a['pool']))
                    c.execute("UPDATE burst_intent SET state='draining',updated=? WHERE tenant=? AND id=?",
                              (now,tenant,a['intent']))
                    self.b._event(c,tenant,a['intent'],'draining',now)

    def status(self,tenant,job):
        tenant,job=label(tenant),label(job)
        with self.store.tx() as c:
            p=self._policy(c,tenant,job)
            attempts=self._attempts(c,tenant,job)
            return dict(tenant=tenant,job=job,cancelled=bool(p['cancelled']),
                        committed_charge=sum(int(a['charge']) for a in attempts),
                        attempts=[dict(a,charge=int(a['charge'])) for a in attempts])


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--db',required=True);parser.add_argument('--request',required=True)
    parser.add_argument('action',choices=('limit','arm','demand','tick','cancel','status'))
    args=parser.parse_args()
    try:
        data=json.loads(Path(args.request).read_text());data.pop('now',None)
        if args.action not in ('limit','status'): data['now']=int(time.time())
        result=getattr(Procurement(Capacity(Path(args.db))),args.action)(**data)
        print(json.dumps(result if result is not None else {'accepted':True}))
    except Exception:
        print('procurement operation rejected; inspect protected operator configuration',file=sys.stderr)
        return 1
    return 0


if __name__=='__main__':
    sys.exit(main())
