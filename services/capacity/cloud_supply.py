"""Read-only regional supply evidence, quota headroom and failover advisory."""
import argparse
from datetime import datetime, timezone
import json
from pathlib import Path
import sys
import time
from urllib.parse import urlsplit

from capacity import Capacity, integer
from bursting import canonical
from cloud_quotes import CloudQuotes, digest, epoch
from cloud_adapters import Rest, part, uuidstr
from federated import MAX_TIME, label

MAX_QUOTA=10**9


def whole(value):
    """Cloud usage APIs may encode integral counters as floats."""
    if type(value) not in (int,float) or not 0<=value<=MAX_QUOTA or value!=int(value):
        raise ValueError('non-integral quota counter')
    return int(value)


def quota_keys(spec, scopes):
    entries=spec['quotas']
    if not isinstance(entries,list) or not 1<=len(entries)<=32:
        raise ValueError('explicit quota mappings required')
    pins={}
    for entry in entries:
        key=(entry['scope'],label(entry['metric']))
        if key[0] not in scopes or key in pins:
            raise ValueError('invalid or duplicate quota mapping')
        pins[key]=integer(entry['per_instance'],1,MAX_QUOTA)
    return pins


def quota_rows(pins, rows):
    """Exact metric mapping; absent/duplicate data must never imply zero usage."""
    found={}
    for scope,metric,limit,used in rows:
        key=(scope,metric)
        if key not in pins:
            continue
        if key in found:
            raise ValueError('duplicate quota metric')
        found[key]=(whole(limit),None if used is None else whole(used))
    return [{'scope':s,'metric':m,'per_instance':n,
             'limit':found.get((s,m),(None,None))[0],
             'used':found.get((s,m),(None,None))[1]}
            for (s,m),n in sorted(pins.items())]


def aws_signals(spec, now, clients=None):
    """Market presence and applied quota. CloudWatch usage is optional."""
    region=part(spec['cloud_region']); account=spec['account']
    if not isinstance(account,str) or len(account)!=12 or not account.isascii() or not account.isdigit():
        raise ValueError('invalid AWS account')
    if clients is None:
        import boto3
        session=boto3.Session(region_name=region)
        clients={name:session.client(name) for name in ('sts','ec2','service-quotas','cloudwatch')}
    if clients['sts'].get_caller_identity()['Account']!=account:
        raise ValueError('AWS account mismatch')
    pins=quota_keys(spec,{'region'})
    zone=part(spec['zone']);instance=part(spec['instance'])
    if not zone.startswith(region):
        raise ValueError('zone mismatch')
    # A marketed instance type is not evidence of available instances.
    params=dict(LocationType='availability-zone',Filters=[
        {'Name':'location','Values':[zone]},{'Name':'instance-type','Values':[instance]}],MaxResults=100)
    marketed=False;seen=set()
    for _ in range(100):
        page=clients['ec2'].describe_instance_type_offerings(**params)
        marketed|=any(r.get('Location')==zone and r.get('InstanceType')==instance
                      for r in page['InstanceTypeOfferings'])
        token=page.get('NextToken')
        if not token:
            break
        if token in seen:
            raise ValueError('repeated offerings page')
        seen.add(token);params['NextToken']=token
    else:
        raise ValueError('offerings page limit')
    rows=[]
    for _,code in pins:
        q=clients['service-quotas'].get_service_quota(ServiceCode='ec2',QuotaCode=code)['Quota']
        if q.get('QuotaCode')!=code or q.get('ServiceCode')!='ec2' or q.get('GlobalQuota') is not False:
            raise ValueError('quota scope mismatch')
        used=None
        metric=q.get('UsageMetric')
        if metric and metric.get('MetricNamespace')=='AWS/Usage' and metric.get('MetricDimensions'):
            # CloudWatch points are time-window observations, not real-time
            # reservations. Take the maximum of all recent complete points.
            end=now-now%60
            start=max(0,end-300)
            data=clients['cloudwatch'].get_metric_statistics(
                Namespace=metric['MetricNamespace'],MetricName=metric['MetricName'],
                Dimensions=[{'Name':k,'Value':v} for k,v in sorted(metric['MetricDimensions'].items())],
                StartTime=datetime.fromtimestamp(start,timezone.utc),
                EndTime=datetime.fromtimestamp(end,timezone.utc),Period=60,Statistics=['Maximum'])
            points=[(epoch(p['Timestamp']),whole(p['Maximum'])) for p in data['Datapoints']]
            recent=[v for t,v in points if start<=t<end]
            if recent and max(t for t,_ in points if start<=t<end)>=end-120:
                used=max(recent)
        rows.append(('region',code,q['Value'],used))
    return dict(marketed=marketed,quotas=quota_rows(pins,rows))


def azure_signals(spec, now, rest=None):
    subscription=uuidstr(spec['account']);region=part(spec['cloud_region'])
    pins=quota_keys(spec,{'region'})
    if rest is None:
        from azure.identity import DefaultAzureCredential
        credential=DefaultAzureCredential()
        rest=Rest('https://management.azure.com',
                  lambda:credential.get_token('https://management.azure.com/.default').token)
    base=f'/subscriptions/{subscription}/providers/Microsoft.Compute/locations/{region}/usages'
    path=base+'?api-version=2025-04-01';seen=set();rows=[]
    for _ in range(100):
        if path in seen:
            raise ValueError('repeated Azure page')
        seen.add(path)
        _,page=rest.request('GET',path)
        for r in page['value']:
            rows.append(('region',r['name']['value'],r['limit'],r['currentValue']))
        link=page.get('nextLink')
        if not link:
            return dict(marketed=None,quotas=quota_rows(pins,rows))
        url=urlsplit(link)
        if (url.scheme,url.netloc,url.path)!=('https','management.azure.com',base) or url.fragment:
            raise ValueError('unexpected Azure usage pagination target')
        path=url.path+'?'+url.query
    raise ValueError('usage page limit')


def gcp_signals(spec, now, rest=None):
    project=part(spec['account']);region=part(spec['cloud_region'])
    pins=quota_keys(spec,{'region','global'})
    if rest is None:
        import google.auth
        from google.auth.transport.requests import Request
        credential,_=google.auth.default(scopes=['https://www.googleapis.com/auth/compute.readonly'])
        def token():
            if not credential.valid:
                credential.refresh(Request())
            return credential.token
        rest=Rest('https://compute.googleapis.com',token)
    rows=[]
    for scope in sorted({s for s,_ in pins}):
        _,data=rest.request('GET',f'/compute/v1/projects/{project}'+
                            (f'/regions/{region}' if scope=='region' else ''))
        if data.get('name')!=(region if scope=='region' else project):
            raise ValueError('GCP quota identity mismatch')
        for r in data['quotas']:
            rows.append((scope,r['metric'],r['limit'],r['usage']))
    return dict(marketed=None,quotas=quota_rows(pins,rows))


class Supply:
    def __init__(self,store,collectors=None):
        self.store=store
        self.prices=CloudQuotes(store)
        self.collectors=collectors if collectors is not None else {
            'aws':aws_signals,'azure':azure_signals,'gcp':gcp_signals}
        with store.tx() as c:
            c.execute("""CREATE TABLE IF NOT EXISTS supply_pin(
                offer TEXT PRIMARY KEY REFERENCES cloud_price_pin(offer),spec TEXT NOT NULL)""")
            c.execute("""CREATE TABLE IF NOT EXISTS supply_quota(
                offer TEXT NOT NULL REFERENCES supply_pin(offer),observed INTEGER NOT NULL,
                marketed INTEGER,quotas TEXT NOT NULL,reference TEXT NOT NULL,
                PRIMARY KEY(offer,observed))""")
            c.execute("""CREATE TABLE IF NOT EXISTS supply_attestation(
                offer TEXT NOT NULL REFERENCES supply_pin(offer),observed INTEGER NOT NULL,
                instances INTEGER NOT NULL,reference TEXT NOT NULL,PRIMARY KEY(offer,observed))""")

    def _pin(self,c,offer):
        catalog=self.prices._offer(c,offer)
        row=c.execute('SELECT spec FROM supply_pin WHERE offer=?',(offer,)).fetchone()
        if not row:
            raise ValueError('no supply mapping')
        return catalog,json.loads(row['spec'])

    def pin(self,offer,*,spec):
        offer=label(offer)
        if not isinstance(spec,dict) or len(canonical(spec))>32768:
            raise ValueError('invalid supply mapping')
        provider=spec['provider']
        if provider not in self.collectors or type(spec['spot']) is not bool:
            raise ValueError('invalid provider or model')
        pins=quota_keys(spec,{'region','global'} if provider=='gcp' else {'region'})
        # The operator must pin every applicable quota (including storage,
        # IP and instance-count constraints if relevant). Even complete
        # quota headroom does not establish allocatable physical supply.
        if not any(s=='region' for s,_ in pins):
            raise ValueError('regional quota mapping required')
        if provider=='gcp' and not any(s=='global' for s,_ in pins):
            raise ValueError('global GCP quota mapping required')
        part(spec['cloud_region']);label(spec['account'])
        integer(spec['gpu_count'],1,128)
        with self.store.tx() as c:
            self.prices._offer(c,offer)
            p=c.execute('SELECT spec FROM cloud_price_pin WHERE offer=?',(offer,)).fetchone()
            if not p:
                raise ValueError('approved price mapping required')
            price=json.loads(p['spec'])
            keys=['provider','cloud_region','gpu_count','spot']
            if provider=='aws':
                keys+=['zone','instance']
            if any(spec[k]!=price[k] for k in keys):
                raise ValueError('supply and price mapping mismatch')
            encoded=canonical(spec)
            old=c.execute('SELECT spec FROM supply_pin WHERE offer=?',(offer,)).fetchone()
            if old and old['spec']!=encoded:
                raise ValueError('supply mapping immutable; use new offer')
            c.execute('INSERT OR IGNORE INTO supply_pin VALUES (?,?)',(offer,encoded))

    @staticmethod
    def _append(c,table,offer,observed,fields):
        # table names are internal constants, never supplied by users.
        old=c.execute(f'SELECT * FROM {table} WHERE offer=? ORDER BY observed DESC LIMIT 1',(offer,)).fetchone()
        values=(offer,observed,*fields)
        if old and observed<=old['observed']:
            if tuple(old)==values:
                return
            raise ValueError('stale or conflicting supply observation')
        marks=','.join('?' for _ in values)
        c.execute(f'INSERT INTO {table} VALUES ({marks})',values)
        c.execute(f'DELETE FROM {table} WHERE offer=? AND observed NOT IN (SELECT observed FROM {table} WHERE offer=? ORDER BY observed DESC LIMIT 256)',(offer,offer))

    def sample(self,offer,*,now=None):
        offer=label(offer);started=int(time.time()) if now is None else now
        integer(started,0,MAX_TIME)
        with self.store.tx() as c:
            _,spec=self._pin(c,offer)
        data=self.collectors[spec['provider']](spec,started)
        observed=int(time.time()) if now is None else now
        integer(observed,started,min(MAX_TIME,started+300))
        marketed=data['marketed']
        if marketed is not None and type(marketed) is not bool:
            raise ValueError('invalid marketed signal')
        pins=quota_keys(spec,{'region','global'} if spec['provider']=='gcp' else {'region'})
        # Revalidate collector contract: no absent or duplicate constraints
        # and no reinterpretation of provider units.
        entries=data['quotas']
        if len(entries)!=len(pins) or {(r['scope'],r['metric']):r['per_instance'] for r in entries}!=pins:
            raise ValueError('quota mapping mismatch')
        rows=[]
        for r in entries:
            limit,used=r['limit'],r['used']
            if limit is not None: whole(limit)
            if used is not None: whole(used)
            if limit is None and used is not None: raise ValueError('usage without quota')
            rows.append(dict(r,limit=limit,used=used))
        rows.sort(key=lambda r:(r['scope'],r['metric']))
        ref=digest([spec,marketed,rows])
        with self.store.tx() as c:
            self._pin(c,offer)
            self._append(c,'supply_quota',offer,observed,(marketed,canonical(rows),ref))
        return dict(offer=offer,observed=observed,marketed=marketed,quotas=rows,reference=ref)

    def refresh(self,*,limit=20,after=None,now=None):
        integer(limit,1,100)
        cursor='' if after is None else label(after)
        with self.store.tx() as c:
            offers=[r[0] for r in c.execute('''SELECT offer FROM supply_pin WHERE offer>?
                AND offer NOT IN (SELECT id FROM burst_retired_offer) ORDER BY offer LIMIT ?''',
                (cursor,limit+1))]
        results=[]
        for offer in offers[:limit]:
            try:
                results.append(self.sample(offer,now=now))
            except Exception:
                results.append(dict(offer=offer,error='collection_rejected'))
        return dict(results=results,next_after=offers[limit-1] if len(offers)>limit else None)

    def attest(self,offer,*,observed,instances,reference,now):
        """Trusted supply only: exact shape, account, region and buying model."""
        offer,reference=label(offer),label(reference)
        integer(now,0,MAX_TIME);integer(observed,max(0,now-3600),now)
        integer(instances,0,100000)
        with self.store.tx() as c:
            catalog,spec=self._pin(c,offer)
            if instances*spec['gpu_count']>catalog['max_count']:
                raise ValueError('attestation exceeds approved cap')
            self._append(c,'supply_attestation',offer,observed,(instances,reference))

    def _forecast(self,c,offer,now,max_age,horizon,min_samples):
        catalog,spec=self._pin(c,offer)
        q=c.execute('SELECT * FROM supply_quota WHERE offer=? AND observed BETWEEN ? AND ? ORDER BY observed DESC LIMIT 1',
                    (offer,max(0,now-max_age),now)).fetchone()
        result=dict(offer=offer,provider=catalog['provider'],region=catalog['region'],gpu_count=spec['gpu_count'],
                    quota_instances=None,marketed=None,forecast_instances=None,quota_observed=None,
                    supply_observed=None,reason=None)
        if q:
            rows=json.loads(q['quotas'])
            result.update(marketed=None if q['marketed'] is None else bool(q['marketed']),quota_observed=q['observed'])
            if all(r['limit'] is not None and r['used'] is not None for r in rows):
                result['quota_instances']=min(max(0,r['limit']-r['used'])//r['per_instance'] for r in rows)
        if result['marketed'] is False:
            return dict(result,reason='not_marketed')
        if result['quota_instances'] is None:
            return dict(result,reason='quota_unknown_or_stale')
        samples=c.execute('SELECT * FROM supply_attestation WHERE offer=? AND observed BETWEEN ? AND ? ORDER BY observed DESC LIMIT 12',
                          (offer,max(0,now-max_age),now)).fetchall()
        result['samples']=len(samples)
        if len(samples)<min_samples:
            return dict(result,reason='insufficient_supply_evidence')
        newest,oldest=samples[0],samples[-1]
        span=newest['observed']-oldest['observed'];projection=now+horizon-newest['observed']
        result.update(supply_observed=newest['observed'],sample_span=span,
                      lower_observed_instances=min(r['instances'] for r in samples))
        if span<=0 or projection>span:
            return dict(result,reason='forecast_horizon_exceeds_evidence')
        loss=max(0,oldest['instances']-newest['instances'])
        adverse=(loss*projection+span-1)//span
        supply=max(0,result['lower_observed_instances']-adverse)
        result['forecast_instances']=min(supply,result['quota_instances'],catalog['max_count']//spec['gpu_count'])
        return result

    def forecast(self,offer,*,now,max_age=300,horizon=30,min_samples=3):
        offer=label(offer);integer(now,0,MAX_TIME);integer(max_age,1,3600)
        integer(horizon,0,max_age);integer(min_samples,3,12)
        with self.store.tx() as c:
            return self._forecast(c,offer,now,max_age,horizon,min_samples)

    def failover(self,tenant,*,primary,now,max_age=300,min_samples=3,diversity='region',**request):
        """Alternative full gangs only; no provisioning or source release."""
        primary=label(primary);integer(now,0,MAX_TIME);integer(max_age,1,3600);integer(min_samples,3,12)
        if diversity not in ('region','provider','either'):
            raise ValueError('invalid diversity preference')
        price=self.prices.rank(tenant,now=now,max_age=max_age,**request)
        ranked=[];rejected=list(price['unverified'])
        with self.store.tx() as c:
            origin=c.execute('SELECT * FROM burst_offer WHERE id=?',(primary,)).fetchone()
            if not origin:
                raise ValueError('unknown primary offer')
            for o in price['ranked']:
                if o['offer']==primary: continue
                different_region=o['region']!=origin['region']
                different_provider=o['provider']!=origin['provider']
                if not {'region':different_region,'provider':different_provider,
                        'either':different_region or different_provider}[diversity]:
                    rejected.append(dict(o,reason='insufficient_diversity'));continue
                if not c.execute('SELECT 1 FROM supply_pin WHERE offer=?',(o['offer'],)).fetchone():
                    rejected.append(dict(o,reason='no_supply_mapping'));continue
                if c.execute('SELECT 1 FROM burst_retired_offer WHERE id=?',(o['offer'],)).fetchone():
                    rejected.append(dict(o,reason='retired_offer'));continue
                if o['ready_by']-now>max_age:
                    rejected.append(dict(o,reason='lead_exceeds_forecast_window'));continue
                evidence=self._forecast(c,o['offer'],now,max_age,o['ready_by']-now,min_samples)
                if evidence['reason'] or evidence['forecast_instances']<o['instances']:
                    rejected.append(dict(o,supply=evidence,reason=evidence['reason'] or 'projected_shortage'));continue
                ranked.append(dict(o,supply=evidence,spare_instances=evidence['forecast_instances']-o['instances']))
        ranked.sort(key=lambda r:(r['conservative_charge'],-r['spare_instances'],r['spot'],r['offer']))
        return dict(advisory_only=True,primary=primary,local=price['local'],ranked=ranked,rejected=rejected)


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--db',required=True);p.add_argument('--request',required=True)
    p.add_argument('action',choices=('pin','sample','refresh','attest','forecast','failover'))
    args=p.parse_args()
    try:
        data=json.loads(Path(args.request).read_text());data.pop('now',None)
        if args.action not in ('pin','sample','refresh'):data['now']=int(time.time())
        result=getattr(Supply(Capacity(Path(args.db))),args.action)(**data)
        print(json.dumps(result if result is not None else {'accepted':True}))
    except Exception:
        print('cloud supply operation rejected; inspect protected operator configuration',file=sys.stderr)
        return 1
    return 0


if __name__=='__main__':
    sys.exit(main())
