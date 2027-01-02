"""Historical allocation risk and quote-backed capacity advisory.

Duration and cohort outcome metrics are evidence, not calibrated probabilities.
All quotes and risk settings are administrator-controlled.
"""
import argparse
import hashlib
import json
import sys
import time
from pathlib import Path
from statistics import median_low

from bursting import Bursting, canonical
from capacity import Capacity, integer
from federated import MAX_TIME, label
from standby import Standby


class Intelligence:
    def __init__(self,store):
        self.store=store
        self.b=Bursting(store)
        self.standby=Standby(store)
        with store.tx() as c:
            c.execute("""CREATE TABLE IF NOT EXISTS offer_quote(
                offer TEXT NOT NULL REFERENCES burst_offer(id),observed INTEGER NOT NULL,
                rate INTEGER NOT NULL,available INTEGER NOT NULL,reference TEXT NOT NULL,
                PRIMARY KEY(offer,observed))""")
            c.execute("""CREATE TABLE IF NOT EXISTS standby_intelligence(
                tenant TEXT NOT NULL,source TEXT NOT NULL,lookback INTEGER NOT NULL,
                min_launches INTEGER NOT NULL,min_exposures INTEGER NOT NULL,
                max_age INTEGER NOT NULL,PRIMARY KEY(tenant,source),
                FOREIGN KEY(tenant,source) REFERENCES standby_policy(tenant,source))""")

    def quote(self,offer,*,observed,rate,available,reference,now):
        """Trusted comparable per-GPU-second quotes; not proof of capacity."""
        offer,reference=label(offer),label(reference)
        integer(now,0,MAX_TIME);integer(observed,max(0,now-3600),now)
        integer(rate,0);integer(available,0,100000)
        with self.store.tx() as c:
            catalog=c.execute('SELECT max_count FROM burst_offer WHERE id=?',(offer,)).fetchone()
            if not catalog or available>catalog['max_count']:
                raise ValueError('unknown offer or quote exceeds configured capacity')
            old=c.execute('SELECT observed,rate,available,reference FROM offer_quote WHERE offer=? ORDER BY observed DESC LIMIT 1',(offer,)).fetchone()
            row=(observed,rate,available,reference)
            if old and observed<=old['observed']:
                if tuple(old)==row:
                    return
                raise ValueError('stale or conflicting offer quote')
            c.execute('INSERT INTO offer_quote VALUES (?,?,?,?,?)',(offer,*row))
            c.execute('DELETE FROM offer_quote WHERE offer=? AND observed NOT IN (SELECT observed FROM offer_quote WHERE offer=? ORDER BY observed DESC LIMIT 256)',(offer,offer))

    @staticmethod
    def _rows(c,offer,now):
        return c.execute("""SELECT b.tenant,b.id,b.count,b.state,p.observed AS inventory_at,p.ready AS inventory_ready,
            (EXISTS (SELECT 1 FROM federation_pool_fence f WHERE f.cluster=b.cluster AND f.pool=b.pool)
             OR EXISTS (SELECT 1 FROM federation_quarantine q WHERE q.cluster=b.cluster AND q.pool=b.pool AND q.cleared IS NULL)) AS blocked,
            MAX(CASE WHEN e.event='requested' THEN e.observed END) AS requested,
            MAX(CASE WHEN e.event='ready' THEN e.observed END) AS ready,
            MAX(CASE WHEN e.event='failed' THEN e.observed END) AS failed,
            MAX(CASE WHEN e.event='unusable' THEN e.observed END) AS unusable,
            MAX(CASE WHEN e.event='not-admitted' THEN e.observed END) AS not_admitted,
            MAX(CASE WHEN e.event='draining' THEN e.observed END) AS draining,
            MAX(CASE WHEN e.event='notice' THEN e.observed END) AS notice,
            MAX(CASE WHEN e.event='terminated' THEN e.observed END) AS terminated
            FROM burst_intent b JOIN burst_lifecycle e ON e.tenant=b.tenant AND e.intent=b.id
                AND e.observed<=?
            LEFT JOIN federation_pool p ON p.cluster=b.cluster AND p.pool=b.pool
            WHERE b.offer=? GROUP BY b.tenant,b.id""",(now,offer)).fetchall()

    def _history(self,c,offer,now,lookback,min_launches,min_exposures,max_age):
        if not c.execute('SELECT 1 FROM burst_offer WHERE id=?',(offer,)).fetchone():
            raise ValueError('unknown offer')
        rows=self._rows(c,offer,now)
        anchors=[]
        for r in rows:
            anchors.extend(r[k] for k in ('ready','unusable') if r[k] is not None)
            if r['ready'] is not None:
                anchors.extend(r[k] for k in ('draining','notice') if r[k] is not None)
            if r['ready'] is not None and r['state']=='ready' and not r['blocked'] and r['inventory_ready'] and r['inventory_at']<=now:
                anchors.append(r['inventory_at'])
        asof=max(anchors,default=None)
        result=dict(offer=offer,asof=asof,ready=False,risk_bps=None,
                    resolved_launches=0,unusable_launches=0,unresolved_launches=0,closed_without_allocation=0,not_admitted_launches=0,
                    exposed_allocations=0,notice_allocations=0,exposed_gpu_seconds=0)
        if asof is None:
            return dict(result,reason='no_lifecycle_evidence')
        start=max(0,asof-lookback)
        for r in rows:
            resolved=next((r[k] for k in ('ready','unusable') if r[k] is not None),None)
            # Only count post-instrumentation launch cohorts with explicit
            # request and verified outcome. Unknown remains unknown.
            if r['requested'] is not None and start<=r['requested']<=asof:
                if r['failed'] is not None and r['failed']<=asof:
                    # A no-allocation closure can be an expired/unattempted
                    # request; do not classify it as provider unreliability.
                    result['closed_without_allocation']+=1
                elif r['not_admitted'] is not None and r['not_admitted']<=asof:
                    result['not_admitted_launches']+=1
                elif resolved is None:
                    result['unresolved_launches']+=1
                elif r['requested']<=resolved<=asof:
                    result['resolved_launches']+=1
                    result['unusable_launches']+=int(r['ready'] is None)
            if r['ready'] is None:
                continue
            # End of usable admission is first drain/notice/termination, not
            # an assumption of VM death. For still-ready pools use the last
            # verified observation rather than extending stale exposure to now.
            ends=[r[k] for k in ('draining','notice','terminated') if r[k] is not None]
            if ends:
                end=min(ends)
            elif r['state']=='ready' and not r['blocked'] and r['inventory_ready'] and r['inventory_at'] is not None:
                end=min(asof,r['inventory_at'])
            else:
                end=r['ready']
            duration=max(0,min(asof,end)-max(start,r['ready']))
            notice=r['notice'] is not None and start<=r['notice']<=asof and r['ready']<=r['notice']
            if duration or notice:
                result['exposed_allocations']+=1
                result['notice_allocations']+=int(notice)
                result['exposed_gpu_seconds']+=duration*r['count']
        def bps(n,d):
            return (n*10000+d-1)//d if d else None
        result.update(launch_unusable_bps=bps(result['unusable_launches'],result['resolved_launches']),
                      observed_notice_bps=bps(result['notice_allocations'],result['exposed_allocations']))
        if now-asof>max_age:
            return dict(result,reason='stale_lifecycle_evidence')
        if result['resolved_launches']<min_launches or result['exposed_allocations']<min_exposures:
            return dict(result,reason='insufficient_observed_cohort')
        # Heuristic severity on a common bounded scale, not probability of
        # a future interruption. Do not combine correlated observations.
        return dict(result,ready=True,reason=None,
                    risk_bps=max(result['launch_unusable_bps'],result['observed_notice_bps']))

    def history(self,offer,*,now,lookback=86400*7,min_launches=5,min_exposures=5,max_age=300):
        offer=label(offer);integer(now,0,MAX_TIME);integer(lookback,60,86400*90)
        integer(min_launches,3,10000);integer(min_exposures,3,10000);integer(max_age,1,3600)
        with self.store.tx() as c:
            return self._history(c,offer,now,lookback,min_launches,min_exposures,max_age)

    def _quote_summary(self,c,offer,now,max_age,min_samples,ready_by):
        rows=c.execute('SELECT * FROM offer_quote WHERE offer=? AND observed>=? AND observed<=? ORDER BY observed DESC LIMIT 12',
                       (offer,max(0,now-max_age),now)).fetchall()
        if len(rows)<min_samples:
            return dict(ready=False,reason='insufficient_fresh_quotes',samples=len(rows))
        rates=[r['rate'] for r in rows];available=[r['available'] for r in rows]
        # Bounded adverse-trend projection only over a horizon no longer
        # than the actual sample span; improving trends never increase the
        # conservative capacity or decrease the conservative price estimate.
        span=rows[0]['observed']-rows[-1]['observed']
        horizon=ready_by-rows[0]['observed']
        summary=dict(samples=len(rows),asof=rows[0]['observed'],sample_span=span,
                     horizon=horizon,median_rate=median_low(rates),upper_observed_rate=max(rates),
                     lower_observed_available=min(available),latest_available=available[0])
        if not 0<=horizon<=span or span<=0:
            return dict(summary,ready=False,reason='forecast_horizon_exceeds_sample_span')
        def ceildiv(n,d):
            return (n+d-1)//d
        decrease=ceildiv(max(0,available[-1]-available[0])*horizon,span)
        increase=ceildiv(max(0,rates[0]-rates[-1])*horizon,span)
        return dict(summary,ready=True,forecast_available=max(0,min(available)-decrease),
                    forecast_upper_rate=max(rates)+increase)

    def recommend(self,tenant,*,now,quote_max_age=300,min_samples=3,**request):
        tenant=label(tenant);integer(now,0,MAX_TIME);integer(quote_max_age,1,3600);integer(min_samples,3,12)
        req=self.b._request(**request)
        with self.store.tx() as c:
            plan=self.b._forecast(c,tenant,req,now)
            choices=[];unverified=[]
            for offer in plan['offers']:
                summary=self._quote_summary(c,offer['offer'],now,quote_max_age,min_samples,offer['ready_by'])
                if not summary['ready']:
                    unverified.append(dict(offer,quote=summary));continue
                count=offer['count']
                if summary['forecast_available']<count:
                    unverified.append(dict(offer,quote=summary,reason='observed_capacity_below_gang'));continue
                upper_charge=summary['forecast_upper_rate']*count*(req['end']-now)
                if upper_charge>req['max_charge']:
                    unverified.append(dict(offer,quote=summary,reason='observed_price_above_budget'));continue
                # Quote-based advice never overwrites immutable catalog rates.
                choices.append(dict(offer,quote=summary,upper_observed_charge=upper_charge,
                                    conservative_charge=max(offer['estimated_charge'],upper_charge)))
            choices.sort(key=lambda x:(x['conservative_charge'],x['spot'],x['ready_by'],x['offer']))
            return dict(advisory_only=True,local=plan['local'],reason=plan.get('reason'),
                        ranked_offers=choices,unverified_offers=unverified)

    def enable(self,tenant,source,*,lookback,min_launches,min_exposures,max_age):
        tenant,source=map(label,(tenant,source))
        integer(lookback,60,86400*90);integer(min_launches,3,10000)
        integer(min_exposures,3,10000);integer(max_age,1,3600)
        record=(tenant,source,lookback,min_launches,min_exposures,max_age)
        with self.store.tx() as c:
            p=c.execute('SELECT spec,disabled FROM standby_policy WHERE tenant=? AND source=?',(tenant,source)).fetchone()
            if not p or p['disabled'] or max_age!=json.loads(p['spec'])['max_age']:
                raise ValueError('armed standby and compatible freshness policy required')
            old=c.execute('SELECT * FROM standby_intelligence WHERE tenant=? AND source=?',(tenant,source)).fetchone()
            if old:
                if tuple(old)!=record:
                    raise ValueError('intelligence policy immutable')
                return
            c.execute('INSERT INTO standby_intelligence VALUES (?,?,?,?,?,?)',record)

    def tick(self,*,now):
        integer(now,0,MAX_TIME)
        with self.store.tx() as c:
            rows=c.execute("""SELECT i.*,b.offer FROM standby_intelligence i JOIN standby_policy p
                ON i.tenant=p.tenant AND i.source=p.source JOIN burst_intent b
                ON b.tenant=p.tenant AND b.id=p.source_burst JOIN federation_hold h
                ON h.tenant=i.tenant AND h.id=i.source
                WHERE p.disabled=0 AND h.state='held' AND h.end>? AND b.state IN ('ready','draining')""",(now,)).fetchall()
            outcomes=[]
            for r in rows:
                report=self._history(c,r['offer'],now,r['lookback'],r['min_launches'],r['min_exposures'],r['max_age'])
                result=dict(tenant=r['tenant'],source=r['source'],report=report,published=False)
                if report['ready']:
                    old=c.execute('SELECT observed FROM standby_signal WHERE tenant=? AND source=?',(r['tenant'],r['source'])).fetchone()
                    # Never extend the life of an unchanged observation or
                    # overwrite a same/newer manual supervisor signal.
                    if not old or report['asof']>old['observed']:
                        ref='history-'+hashlib.sha256(canonical(report).encode()).hexdigest()
                        c.execute("""INSERT INTO standby_signal VALUES (?,?,?,?,?) ON CONFLICT(tenant,source)
                            DO UPDATE SET observed=excluded.observed,risk=excluded.risk,reference=excluded.reference""",
                                  (r['tenant'],r['source'],report['asof'],report['risk_bps'],ref))
                        result['published']=True
                outcomes.append(result)
            return outcomes


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--db',required=True)
    p.add_argument('action',choices=('quote','history','recommend','enable','tick'))
    p.add_argument('--request',help='protected administrator JSON file')
    args=p.parse_args()
    try:
        engine=Intelligence(Capacity(Path(args.db)))
        data={} if args.action=='tick' else json.loads(Path(args.request).read_text())
        data.pop('now',None)
        if args.action!='enable':
            data['now']=int(time.time())
        result=getattr(engine,args.action)(**data)
        print(json.dumps(result if result is not None else {'accepted':True}))
    except Exception:
        print('intelligence operation rejected; inspect protected operator logs',file=sys.stderr)
        return 1
    return 0


if __name__=='__main__':
    sys.exit(main())
