"""Sample-backed GPU demand forecasts and atomic burst approval.

Forecasts apply to a single workload profile's requested whole-accelerator
gang, not aggregate utilization or a distributed training performance model.
No Kubernetes job is modified by this module.
"""
import hashlib
import json
from statistics import median_low
from fractions import Fraction

from bursting import Bursting, canonical
from capacity import integer
from federated import MAX_TIME, label


def ceildiv(x, y):
    return -(-x // y)


class Elasticity:
    def __init__(self, store):
        self.store = store
        self.bursting = Bursting(store)
        with store.tx() as c:
            c.execute('''CREATE TABLE IF NOT EXISTS elasticity_policy(
                tenant TEXT NOT NULL REFERENCES federation_policy(tenant), profile TEXT NOT NULL,
                spec TEXT NOT NULL, PRIMARY KEY(tenant,profile))''')
            c.execute('''CREATE TABLE IF NOT EXISTS elasticity_sample(
                tenant TEXT NOT NULL, profile TEXT NOT NULL, observed INTEGER NOT NULL,
                demand INTEGER NOT NULL, allocated INTEGER NOT NULL,
                PRIMARY KEY(tenant,profile,observed),
                FOREIGN KEY(tenant,profile) REFERENCES elasticity_policy(tenant,profile))''')
            c.execute('''CREATE TABLE IF NOT EXISTS elasticity_approval(
                tenant TEXT NOT NULL, profile TEXT NOT NULL, proposal TEXT NOT NULL,
                intent TEXT NOT NULL, approved INTEGER NOT NULL, PRIMARY KEY(tenant,profile,proposal),
                FOREIGN KEY(tenant,profile) REFERENCES elasticity_policy(tenant,profile),
                FOREIGN KEY(tenant,intent) REFERENCES burst_intent(tenant,id))''')
            c.execute('''CREATE TABLE IF NOT EXISTS elasticity_benchmark(
                tenant TEXT NOT NULL, profile TEXT NOT NULL, count INTEGER NOT NULL,
                observed INTEGER NOT NULL, throughput INTEGER NOT NULL, latency INTEGER NOT NULL,
                peak_memory INTEGER NOT NULL, device_memory INTEGER NOT NULL, duration INTEGER NOT NULL,
                success INTEGER NOT NULL, PRIMARY KEY(tenant,profile,count,observed),
                FOREIGN KEY(tenant,profile) REFERENCES elasticity_policy(tenant,profile))''')
            c.execute('CREATE INDEX IF NOT EXISTS elasticity_cooldown ON elasticity_approval(tenant,profile,approved)')

    def policy(self, tenant, profile, *, resource, sku, memory, regions, datasets,
               exclude_clusters, allow_spot, minimum, maximum, period, points,
               lead, duration, headroom_bps, cooldown, max_charge, elastic):
        tenant,profile=label(tenant),label(profile)
        integer(minimum,1,128); integer(maximum,minimum,128)
        integer(period,10,3600); integer(points,6,48)
        if points % 2:
            raise ValueError('history points must be even')
        integer(lead,1,86400); integer(duration,1,86400*30)
        integer(headroom_bps,0,10000); integer(cooldown,period,86400*7)
        if type(elastic) is not bool:
            raise ValueError('invalid elasticity opt-in')
        validated=self.bursting._request(allow_spot=allow_spot,resource=resource,sku=sku,
            memory=memory,count=minimum,start=0,end=duration,max_charge=max_charge,
            regions=regions,datasets=datasets,exclude_clusters=exclude_clusters)
        for key in ('start','end','count'):
            del validated[key]
        spec=dict(validated,minimum=minimum,maximum=maximum,period=period,points=points,
                  lead=lead,duration=duration,headroom_bps=headroom_bps,cooldown=cooldown,elastic=elastic)
        encoded=canonical(spec)
        with self.store.tx() as c:
            old=c.execute('SELECT spec FROM elasticity_policy WHERE tenant=? AND profile=?',(tenant,profile)).fetchone()
            if old:
                if old['spec']!=encoded:
                    raise ValueError('policy immutable; register a new profile')
                return
            c.execute('INSERT INTO elasticity_policy VALUES (?,?,?)',(tenant,profile,encoded))

    @staticmethod
    def _policy(c, tenant, profile):
        row=c.execute('SELECT spec FROM elasticity_policy WHERE tenant=? AND profile=?',
                      (label(tenant),label(profile))).fetchone()
        if not row:
            raise ValueError('unknown demand profile')
        return json.loads(row['spec'])

    def sample(self,tenant,profile,*,observed,demand,allocated,now):
        integer(now,0,MAX_TIME); integer(observed,0,now)
        integer(demand,0,100000); integer(allocated,0,100000)
        with self.store.tx() as c:
            p=self._policy(c,tenant,profile)
            if observed%p['period']:
                raise ValueError('sample must align with UTC bucket')
            old=c.execute('''SELECT * FROM elasticity_sample WHERE tenant=? AND profile=?
                ORDER BY observed DESC LIMIT 1''',(tenant,profile)).fetchone()
            if old and observed<=old['observed']:
                if observed==old['observed'] and (demand,allocated)==(old['demand'],old['allocated']):
                    return
                raise ValueError('stale or conflicting sample')
            c.execute('INSERT INTO elasticity_sample VALUES (?,?,?,?,?)',(tenant,profile,observed,demand,allocated))
            # Bound storage while retaining enough history for every policy.
            c.execute('DELETE FROM elasticity_sample WHERE tenant=? AND profile=? AND observed<?',
                      (tenant,profile,max(0,observed-p['period']*95)))

    def _forecast(self,c,tenant,profile,now):
        p=self._policy(c,tenant,profile)
        rows=list(reversed(c.execute('''SELECT observed,demand,allocated FROM elasticity_sample
            WHERE tenant=? AND profile=? ORDER BY observed DESC LIMIT ?''',
            (tenant,profile,p['points'])).fetchall()))
        result=dict(profile=profile,ready=False,reason='insufficient_history',offers=[])
        if len(rows)<p['points']:
            return result
        last=rows[-1]['observed']
        if not 0<=now-last<p['period']*2:
            return dict(result,reason='stale_history')
        if any(b['observed']-a['observed']!=p['period'] for a,b in zip(rows,rows[1:])):
            return dict(result,reason='gapped_history')
        demands=[r['demand'] for r in rows]
        half=len(demands)//2
        # Robust nonnegative trend between half-window medians; keep the
        # recent peak as a floor and add bounded policy-defined headroom.
        older=median_low(demands[:half])
        recent=median_low(demands[half:])
        horizon=ceildiv(p['lead']+2*p['period'],p['period'])
        trend=ceildiv(max(0,recent-older)*horizon,half)
        raw=max(max(demands[half:]),recent+trend)
        forecast=max(p['minimum'],ceildiv(raw*(10000+p['headroom_bps']),10000))
        allocated=rows[-1]['allocated']
        result=dict(result,ready=True,reason=None,forecast=forecast,allocated=allocated,
                    latest_observed=last,trend_increment=trend,checkpoint_required=False)
        if forecast>p['maximum']:
            return dict(result,reason='policy_maximum_exceeded',direction='blocked')
        # Downsize advice only for explicitly elastic workloads, after three
        # consecutive observations with a stable allocation and low demand.
        if forecast<allocated:
            stable=all(r['allocated']==allocated and r['demand']<=forecast for r in rows[-3:])
            return dict(result,direction='downsize' if p['elastic'] and stable else 'hold',
                        checkpoint_required=bool(p['elastic'] and stable),
                        reason='checkpoint_and_rebenchmark' if p['elastic'] and stable else 'downsize_not_safe')
        if forecast==allocated:
            return dict(result,direction='hold',reason='no_growth_needed')
        # Align forecast window to telemetry, not evaluation seconds. A
        # proposal identity stays stable until its input sample changes.
        start=last+2*p['period']+p['lead']
        end=start+p['duration']
        if end>MAX_TIME:
            return dict(result,direction='blocked',reason='window_out_of_range')
        request={k:p[k] for k in ('resource','sku','memory','max_charge','regions',
                                 'datasets','exclude_clusters','allow_spot')}
        request.update(count=forecast,start=start,end=end)
        plan=self.bursting._forecast(c,tenant,request,now)
        proposal=hashlib.sha256(canonical([tenant,profile,p,[list(r) for r in rows],request]).encode()).hexdigest()
        cooldown=c.execute('SELECT MAX(approved) FROM elasticity_approval WHERE tenant=? AND profile=?',
                           (tenant,profile)).fetchone()[0]
        result.update(direction='grow',request=request,proposal=proposal,capacity_plan=plan,
                      offers=plan['offers'],approval_allowed=bool(plan['offers']))
        if cooldown is not None and now<cooldown+p['cooldown']:
            result.update(reason='cooldown',approval_allowed=False)
        elif not plan['offers']:
            result.update(reason=plan.get('reason') or plan['local']['reason'] or 'capacity_available',
                          approval_allowed=False)
        return result

    def forecast(self,tenant,profile,*,now):
        integer(now,0,MAX_TIME)
        with self.store.tx() as c:
            return self._forecast(c,label(tenant),label(profile),now)

    def approve(self,tenant,profile,proposal,*,now):
        tenant,profile=label(tenant),label(profile)
        if not isinstance(proposal,str) or len(proposal)!=64 or any(ch not in '0123456789abcdef' for ch in proposal):
            raise ValueError('invalid proposal identity')
        integer(now,0,MAX_TIME)
        with self.store.tx() as c:
            old=c.execute('SELECT intent FROM elasticity_approval WHERE tenant=? AND profile=? AND proposal=?',
                          (tenant,profile,proposal)).fetchone()
            if old:
                return self.bursting._result(self.bursting._row(c,tenant,old['intent']))
            current=self._forecast(c,tenant,profile,now)
            if current.get('proposal')!=proposal or not current.get('approval_allowed'):
                raise ValueError('proposal stale or not eligible for approval')
            # Same SQLite transaction for proposal validation, capacity and
            # budget admission, durable intent creation and cooldown accounting.
            intent='elastic-'+proposal
            result=self.bursting._create(c,tenant,intent,current['request'],now)
            c.execute('INSERT INTO elasticity_approval VALUES (?,?,?,?,?)',(tenant,profile,proposal,intent,now))
            return result

    def benchmark(self,tenant,profile,*,count,observed,throughput,latency,peak_memory,
                  device_memory,duration,success,now):
        """Append trusted comparable trials for the exact policy workload."""
        integer(now,0,MAX_TIME); integer(observed,0,now)
        integer(throughput,0); integer(latency,0); integer(device_memory)
        integer(peak_memory,0,device_memory); integer(duration,60,86400)
        if type(success) is not bool or (success and (not throughput or not latency)):
            raise ValueError('invalid trial')
        with self.store.tx() as c:
            p=self._policy(c,tenant,profile)
            integer(count,p['minimum'],p['maximum'])
            if device_memory<p['memory']:
                raise ValueError('benchmark device below policy memory requirement')
            record=(tenant,profile,count,observed,throughput,latency,peak_memory,device_memory,duration,int(success))
            old=c.execute("""SELECT * FROM elasticity_benchmark WHERE tenant=? AND profile=? AND count=?
                ORDER BY observed DESC LIMIT 1""",(tenant,profile,count)).fetchone()
            if old and observed<=old['observed']:
                if tuple(old)==record:
                    return
                raise ValueError('stale or conflicting benchmark')
            c.execute('INSERT INTO elasticity_benchmark VALUES (?,?,?,?,?,?,?,?,?,?)',record)
            c.execute("""DELETE FROM elasticity_benchmark WHERE tenant=? AND profile=? AND count=?
                AND observed NOT IN (SELECT observed FROM elasticity_benchmark
                WHERE tenant=? AND profile=? AND count=? ORDER BY observed DESC LIMIT 20)""",
                (tenant,profile,count,tenant,profile,count))

    def rightsize(self,tenant,profile,*,current,min_throughput,max_latency,max_memory_bps,now):
        """Compare worst observed candidate against best measured baseline.

        GPU-time/work is an efficiency proxy, not an invoice or performance
        guarantee. Failed or SLO-violating trials disqualify a candidate.
        """
        integer(now,0,MAX_TIME); integer(min_throughput); integer(max_latency)
        integer(max_memory_bps,1,10000)
        with self.store.tx() as c:
            p=self._policy(c,tenant,profile)
            integer(current,p['minimum'],p['maximum'])
            rows=c.execute("""SELECT * FROM elasticity_benchmark WHERE tenant=? AND profile=?
                AND observed>=? AND observed<=? ORDER BY count,observed""",
                (tenant,profile,max(0,now-7*86400),now)).fetchall()
        groups={}
        for r in rows:
            groups.setdefault(r['count'],[]).append(r)
        def valid(group):
            return len(group)>=3 and all(
                r['success'] and r['throughput']>=min_throughput and r['latency']<=max_latency
                and r['peak_memory']*10000<=max_memory_bps*r['device_memory'] for r in group)
        result=dict(current=current,recommendation=None,reason='baseline_unverified',candidates=[])
        baseline=groups.get(current,[])
        if not valid(baseline):
            return result
        best_baseline=max(r['throughput'] for r in baseline)
        for count,group in groups.items():
            if count>=current or not valid(group):
                continue
            worst=min(r['throughput'] for r in group)
            if count*best_baseline>=current*worst:
                continue
            result['candidates'].append(dict(count=count,trials=len(group),minimum_throughput=worst,
                maximum_latency=max(r['latency'] for r in group),
                maximum_memory_bps=max(ceildiv(r['peak_memory']*10000,r['device_memory']) for r in group),
                gpu_seconds_per_1000_units=ceildiv(count*1000,worst)))
        result['candidates'].sort(key=lambda x:(Fraction(x['count'],x['minimum_throughput']),x['count']))
        if not p['elastic']:
            result['reason']='elasticity_not_enabled'
        elif not result['candidates']:
            result['reason']='no_benchmarked_improvement'
        else:
            result.update(recommendation=result['candidates'][0]['count'],reason='checkpoint_and_rebenchmark',
                          checkpoint_required=True)
        return result
