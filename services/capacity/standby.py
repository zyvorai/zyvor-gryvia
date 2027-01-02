"""Opt-in Spot standby provisioning with isolated capacity and spend ceilings.

Risk signals are supplied by a trusted supervisor, not fabricated from a
cloud price or a statistical guess. No provider SDK or source fence lives here.
"""
import argparse
import hashlib
import json
import sys
import time
from pathlib import Path

from bursting import Bursting, canonical
from capacity import Capacity, integer
from federated import MAX_TIME, label, labels


class Standby:
    def __init__(self,store):
        self.store=store
        self.b=Bursting(store)
        with store.tx() as c:
            c.execute("""CREATE TABLE IF NOT EXISTS standby_limit(
                tenant TEXT PRIMARY KEY REFERENCES federation_policy(tenant),
                extra_gpus INTEGER NOT NULL,charge TEXT NOT NULL)""")
            c.execute("""CREATE TABLE IF NOT EXISTS standby_policy(
                tenant TEXT NOT NULL,source TEXT NOT NULL,source_burst TEXT NOT NULL,spec TEXT NOT NULL,
                disabled INTEGER NOT NULL DEFAULT 0,PRIMARY KEY(tenant,source),
                FOREIGN KEY(tenant,source) REFERENCES federation_hold(tenant,id),
                FOREIGN KEY(tenant,source_burst) REFERENCES burst_intent(tenant,id))""")
            c.execute("""CREATE TABLE IF NOT EXISTS standby_signal(
                tenant TEXT NOT NULL,source TEXT NOT NULL,observed INTEGER NOT NULL,risk INTEGER NOT NULL,
                reference TEXT NOT NULL,PRIMARY KEY(tenant,source),
                FOREIGN KEY(tenant,source) REFERENCES standby_policy(tenant,source))""")

    def limit(self,tenant,*,extra_gpus,max_charge):
        tenant=label(tenant);integer(extra_gpus,1,128);integer(max_charge,1,10**30)
        with self.store.tx() as c:
            old=c.execute('SELECT extra_gpus,charge FROM standby_limit WHERE tenant=?',(tenant,)).fetchone()
            if old:
                if tuple(old)!=(extra_gpus,str(max_charge)):
                    raise ValueError('standby limit immutable')
                return
            c.execute('INSERT INTO standby_limit VALUES (?,?,?)',(tenant,extra_gpus,str(max_charge)))

    def arm(self,tenant,source,source_burst,*,providers,offer_ids,max_charge,risk_bps,max_age,max_lead,now,launch_slack=30):
        tenant,source,source_burst=map(label,(tenant,source,source_burst))
        providers=labels(providers,nonempty=True);offer_ids=labels(offer_ids,nonempty=True)
        integer(now,0,MAX_TIME);integer(max_charge,1,10**30);integer(risk_bps,1,10000)
        integer(max_age,1,3600);integer(max_lead,2,86400);integer(launch_slack,1,max_lead-1)
        spec=canonical(dict(providers=providers,offer_ids=offer_ids,max_charge=max_charge,risk_bps=risk_bps,max_age=max_age,max_lead=max_lead,launch_slack=launch_slack))
        with self.store.tx() as c:
            old=c.execute('SELECT * FROM standby_policy WHERE tenant=? AND source=?',(tenant,source)).fetchone()
            if old:
                if (old['source_burst'],old['spec'])!=(source_burst,spec):
                    raise ValueError('standby policy immutable')
                return
            if c.execute('SELECT 1 FROM gang_pool WHERE tenant=? AND hold=?',(tenant,source)).fetchone():
                raise ValueError('use coordinated gang replacement')
            h=c.execute('SELECT * FROM federation_hold WHERE tenant=? AND id=?',(tenant,source)).fetchone()
            b=c.execute("""SELECT b.*,o.spot,o.provider FROM burst_intent b JOIN burst_offer o ON b.offer=o.id
                        WHERE b.tenant=? AND b.id=?""",(tenant,source_burst)).fetchone()
            limit=c.execute('SELECT * FROM standby_limit WHERE tenant=?',(tenant,)).fetchone()
            if (not h or h['state']!='held' or h['end']<=now or not b or not b['spot']
                    or b['state'] not in ('ready','draining') or (h['cluster'],h['pool'])!=(b['cluster'],b['pool'])
                    or not limit or h['count']>limit['extra_gpus'] or max_charge>int(limit['charge'])):
                raise ValueError('active Spot-backed source and explicit standby budget required')
            c.execute('INSERT INTO standby_policy VALUES (?,?,?,?,0)',(tenant,source,source_burst,spec))

    def signal(self,tenant,source,*,observed,risk_bps,reference,now):
        tenant,source,reference=map(label,(tenant,source,reference))
        integer(now,0,MAX_TIME);integer(observed,0,now);integer(risk_bps,0,10000)
        with self.store.tx() as c:
            p=c.execute('SELECT * FROM standby_policy WHERE tenant=? AND source=?',(tenant,source)).fetchone()
            if not p or p['disabled'] or now-observed>json.loads(p['spec'])['max_age']:
                raise ValueError('inactive policy or stale risk signal')
            old=c.execute('SELECT * FROM standby_signal WHERE tenant=? AND source=?',(tenant,source)).fetchone()
            if old and observed<=old['observed']:
                if (observed,risk_bps,reference)==(old['observed'],old['risk'],old['reference']):
                    return
                raise ValueError('stale or conflicting risk observation')
            c.execute("""INSERT INTO standby_signal VALUES (?,?,?,?,?) ON CONFLICT(tenant,source)
                         DO UPDATE SET observed=excluded.observed,risk=excluded.risk,reference=excluded.reference""",
                      (tenant,source,observed,risk_bps,reference))

    def _plan(self,c,p,now):
        tenant,source=p['tenant'],p['source']
        h=c.execute('SELECT * FROM federation_hold WHERE tenant=? AND id=?',(tenant,source)).fetchone()
        b=c.execute("""SELECT b.*,o.provider FROM burst_intent b JOIN burst_offer o ON b.offer=o.id
                        WHERE b.tenant=? AND b.id=?""",(tenant,p['source_burst'])).fetchone()
        spec=json.loads(p['spec'])
        if p['disabled'] or h['state']!='held' or now>=h['end'] or b['state'] not in ('ready','draining'):
            return dict(reason='source_inactive',offers=[])
        risk=c.execute('SELECT * FROM standby_signal WHERE tenant=? AND source=?',(tenant,source)).fetchone()
        interrupted=b['state']=='draining' and self.b.federation.blocked(c,h['cluster'],h['pool'])
        if not interrupted and (not risk or not 0<=now-risk['observed']<=spec['max_age'] or risk['risk']<spec['risk_bps']):
            return dict(reason='no_fresh_high_risk_signal',offers=[])
        req=json.loads(h['request'])
        req.update(start=max(now,h['start']),end=h['end'],max_charge=spec['max_charge'],
                   exclude_clusters=sorted(set(req['exclude_clusters'])|{h['cluster']}))
        # Check alternatives under hypothetical logical release; no actual
        # reservation is moved. Do not spend if an already-mapped pool fits.
        plan=self.b.federation._plan(c,tenant,req,now,30,hypothetical_release=source)
        if plan['reason']=='tenant_quota':
            return dict(reason='recovery_quota_unavailable',offers=[])
        if any(c.execute('SELECT 1 FROM workload_node WHERE cluster=? AND pool=?',(x['cluster'],x['pool'])).fetchone()
               and c.execute('SELECT 1 FROM workload_namespace WHERE tenant=? AND cluster=?',(tenant,x['cluster'])).fetchone()
               for x in plan['candidates']):
            return dict(reason='mapped_capacity_available',offers=[])
        limit=c.execute('SELECT * FROM standby_limit WHERE tenant=?',(tenant,)).fetchone()
        outstanding=c.execute("""SELECT b.count,b.estimate FROM burst_standby_link l JOIN burst_intent b
            ON b.tenant=l.tenant AND b.id=l.intent WHERE l.tenant=? AND b.state NOT IN ('failed','terminated')""",(tenant,)).fetchall()
        if sum(x['count'] for x in outstanding)+h['count']>limit['extra_gpus']:
            return dict(reason='standby_gpu_limit',offers=[])
        budget=min(spec['max_charge'],int(limit['charge'])-sum(int(x['estimate']) for x in outstanding))
        policy=c.execute('SELECT regions FROM federation_policy WHERE tenant=?',(tenant,)).fetchone()
        regions=set(json.loads(policy['regions']))
        if req['regions']:
            regions &= set(req['regions'])
        choices=[]
        for o in c.execute("""SELECT * FROM burst_offer o WHERE o.spot=0 AND NOT EXISTS
                              (SELECT 1 FROM burst_retired_offer r WHERE r.id=o.id) ORDER BY id""").fetchall():
            if (o['id'] not in spec['offer_ids'] or o['provider'] not in spec['providers'] or o['region'] not in regions or
                    o['resource']!=req['resource'] or o['sku']!=req['sku'] or o['memory']<req['memory'] or
                    o['lead']+spec['launch_slack']>spec['max_lead'] or now+o['lead']+spec['launch_slack']>=h['end'] or
                    not set(req['datasets']).issubset(json.loads(o['datasets']))):
                continue
            used=c.execute("SELECT COALESCE(SUM(count),0) FROM burst_intent WHERE offer=? AND state NOT IN ('failed','terminated')",(o['id'],)).fetchone()[0]
            estimate=o['rate']*h['count']*(h['end']-now)
            if used+h['count']<=o['max_count'] and estimate<=budget:
                choices.append(dict(offer=o['id'],provider=o['provider'],region=o['region'],
                                    count=h['count'],estimated_charge=estimate,ready_by=now+o['lead']+spec['launch_slack'],
                                    diverse=o['provider']!=b['provider']))
        choices.sort(key=lambda x:(not x['diverse'],x['estimated_charge'],x['ready_by'],x['offer']))
        return dict(reason=None if choices else 'no_feasible_standby_offer',offers=choices,request=req)

    def tick(self,*,now):
        integer(now,0,MAX_TIME)
        self.b.reclaim(now=now)
        results=[]
        with self.store.tx() as c:
            for p in c.execute('SELECT * FROM standby_policy ORDER BY tenant,source').fetchall():
                tenant,source=p['tenant'],p['source']
                link=c.execute('SELECT * FROM burst_standby_link WHERE tenant=? AND source=?',(tenant,source)).fetchone()
                if link:
                    results.append(dict(tenant=tenant,source=source,intent=link['intent'],
                                        state=self.b._row(c,tenant,link['intent'])['state']))
                    continue
                plan=self._plan(c,p,now)
                if not plan['offers']:
                    results.append(dict(tenant=tenant,source=source,state='waiting',reason=plan['reason']))
                    continue
                selected=plan['offers'][0]
                # Durable, deterministic one-shot intent; no source release
                # or provider create call inside this SQLite transaction.
                intent='standby-'+hashlib.sha256(canonical([tenant,source,p['source_burst']]).encode()).hexdigest()
                req=self.b._request(**dict(plan['request'],start=selected['ready_by'],allow_spot=False))
                c.execute("""INSERT INTO burst_intent(tenant,id,offer,request,count,state,created,updated,estimate)
                             VALUES (?,?,?,?,?,'pending',?,?,?)""",
                          (tenant,intent,selected['offer'],canonical(req),selected['count'],now,now,str(selected['estimated_charge'])))
                self.b._event(c,tenant,intent,'requested',now)
                c.execute('INSERT INTO burst_standby_link VALUES (?,?,?,?,0)',(tenant,source,p['source_burst'],intent))
                results.append(dict(tenant=tenant,source=source,state='pending',intent=intent,offer=selected['offer'],
                                    estimated_charge=selected['estimated_charge']))
        return results

    def disarm(self,tenant,source,*,now):
        tenant,source=map(label,(tenant,source));integer(now,0,MAX_TIME)
        with self.store.tx() as c:
            if not c.execute('SELECT 1 FROM standby_policy WHERE tenant=? AND source=?',(tenant,source)).fetchone():
                raise ValueError('unknown policy')
            link=c.execute('SELECT * FROM burst_standby_link WHERE tenant=? AND source=?',(tenant,source)).fetchone()
            if link:
                b=self.b._row(c,tenant,link['intent'])
                standby=c.execute('SELECT target FROM federation_standby WHERE cluster=? AND pool=?',(b['cluster'],b['pool'])).fetchone()
                if standby and standby['target'] is not None:
                    raise ValueError('standby already consumed by verified recovery')
                c.execute('UPDATE burst_standby_link SET cancelled=1 WHERE tenant=? AND source=?',(tenant,source))
                if b['state']=='ready':
                    c.execute('INSERT OR IGNORE INTO federation_pool_fence VALUES (?,?)',(b['cluster'],b['pool']))
                    c.execute("UPDATE burst_intent SET state='draining',updated=? WHERE tenant=? AND id=?",(now,tenant,b['id']))
                    self.b._event(c,tenant,link['intent'],'draining',now)
            c.execute('UPDATE standby_policy SET disabled=1 WHERE tenant=? AND source=?',(tenant,source))

    def status(self):
        with self.store.tx() as c:
            return [dict(r) for r in c.execute("""SELECT p.tenant,p.source,p.source_burst,p.disabled,l.intent,
                b.state,b.estimate,b.cluster,b.pool,s.target FROM standby_policy p
                LEFT JOIN burst_standby_link l ON l.tenant=p.tenant AND l.source=p.source
                LEFT JOIN burst_intent b ON b.tenant=l.tenant AND b.id=l.intent
                LEFT JOIN federation_standby s ON s.cluster=b.cluster AND s.pool=b.pool ORDER BY p.tenant,p.source""")]


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--db',required=True)
    p.add_argument('action',choices=('limit','arm','signal','tick','disarm','status'))
    p.add_argument('--request',help='protected supervisor JSON file')
    args=p.parse_args()
    try:
        engine=Standby(Capacity(Path(args.db)))
        now=int(time.time())
        if args.action in ('tick','status'):
            result=engine.tick(now=now) if args.action=='tick' else engine.status()
        else:
            data=json.loads(Path(args.request).read_text())
            data.pop('now',None)
            if args.action!='limit':
                data['now']=now
            getattr(engine,args.action)(**data)
            result={'accepted':True}
        print(json.dumps(result))
    except Exception:
        print('standby operation rejected; inspect protected operator logs',file=sys.stderr)
        return 1
    return 0


if __name__=='__main__':
    sys.exit(main())
