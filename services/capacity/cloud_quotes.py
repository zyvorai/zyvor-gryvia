"""Read-only USD cloud pricing discovery and conservative procurement advice."""
import argparse
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation, ROUND_CEILING
import hashlib
import json
from pathlib import Path
import sys
import time
from urllib.parse import urlencode, urlsplit
from urllib.request import Request, build_opener, HTTPRedirectHandler, ProxyHandler

from bursting import Bursting, canonical
from capacity import Capacity, integer
from federated import MAX_TIME, label
from spot_intelligence import Intelligence

AZURE = 'https://prices.azure.com/api/retail/prices'
GCP = 'https://cloudbilling.googleapis.com/v1/services/'
MAX_PAGES = 100
MAX_BODY = 8 * 1024 * 1024


def amount(value):
    if isinstance(value, bool) or not isinstance(value, (str, int, Decimal)):
        raise ValueError('invalid decimal price')
    if len(str(value)) > 40:
        raise ValueError('price too large')
    try:
        result = Decimal(value)
    except InvalidOperation as exc:
        raise ValueError('invalid decimal price') from exc
    if not result.is_finite() or not 0 <= result <= 1000000 or result.as_tuple().exponent < -12:
        raise ValueError('price outside supported range')
    return result


def epoch(value):
    d = value if isinstance(value, datetime) else datetime.fromisoformat(value.replace('Z', '+00:00'))
    if d.tzinfo is None:
        raise ValueError('timestamp lacks timezone')
    return integer(int(d.timestamp()), 0, MAX_TIME)


def micros(hourly, count=1):
    return integer(int((amount(hourly)*1000000/(3600*count)).to_integral_value(rounding=ROUND_CEILING)), 0)


def digest(value):
    return hashlib.sha256(canonical(value).encode()).hexdigest()


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        raise ValueError('pricing API redirects are forbidden')


def get_json(url, headers=None):
    # No configurable destinations, redirects or ambient HTTP proxy.
    opener = build_opener(ProxyHandler({}), NoRedirect())
    with opener.open(Request(url, headers=headers or {}), timeout=20) as response:
        raw = response.read(MAX_BODY+1)
    if len(raw) > MAX_BODY:
        raise ValueError('pricing response exceeds limit')
    return json.loads(raw, parse_float=Decimal)


def latest(rows, now):
    eligible = [(at, price) for at, price in rows if at <= now]
    if not eligible:
        raise ValueError('no effective matching price')
    at = max(t for t, _ in eligible)
    rates = {price for t, price in eligible if t == at}
    if len(rates) != 1:
        raise ValueError('conflicting effective prices')
    return at, rates.pop()


def aws_price(spec, now, client=None):
    if client is None:
        import boto3
        client = boto3.client('ec2', region_name=spec['cloud_region'])
    if not spec['spot']:
        raise ValueError('AWS collector currently supports Spot only')
    zone, instance = label(spec['zone']), label(spec['instance'])
    if not zone.startswith(spec['cloud_region']):
        raise ValueError('zone does not match region')
    types = client.describe_instance_types(InstanceTypes=[instance])['InstanceTypes']
    if len(types) != 1 or types[0]['InstanceType'] != instance:
        raise ValueError('instance shape not found')
    gpus = types[0].get('GpuInfo', {}).get('Gpus', [])
    if (not gpus or sum(integer(g['Count'], 1, 128) for g in gpus) != spec['gpu_count']
            or any(g['Name'].casefold() != spec['gpu_model'].casefold()
                   or g['Manufacturer'].casefold() != spec['manufacturer'].casefold()
                   or g['MemoryInfo']['SizeInMiB'] < spec['memory'] for g in gpus)):
        raise ValueError('GPU shape does not match approved offer')
    params = dict(InstanceTypes=[instance], ProductDescriptions=['Linux/UNIX'],
                  AvailabilityZone=zone, MaxResults=100,
                  StartTime=datetime.fromtimestamp(max(0, now-86400), timezone.utc),
                  EndTime=datetime.fromtimestamp(now, timezone.utc))
    rows, seen = [], set()
    for _ in range(MAX_PAGES):
        page = client.describe_spot_price_history(**params)
        for r in page['SpotPriceHistory']:
            if (r['InstanceType'], r['AvailabilityZone'], r['ProductDescription']) == (instance, zone, 'Linux/UNIX'):
                rows.append((epoch(r['Timestamp']), amount(r['SpotPrice'])))
        token = page.get('NextToken')
        if not token:
            break
        if token in seen:
            raise ValueError('repeated pagination token')
        seen.add(token)
        params['NextToken'] = token
    else:
        raise ValueError('pricing pagination limit')
    at, price = latest(rows, now)
    # Spot prices are change events; the API can return the rate effective
    # at the start of the interval. Reject very old evidence conservatively.
    if at < now-86400:
        raise ValueError('stale Spot price')
    return at, price


def azure_price(spec, now, fetch=get_json):
    region, instance, meter = map(label, (spec['cloud_region'], spec['instance'], spec['meter']))
    query = dict(currencyCode="'USD'", **{'api-version':'2023-01-01-preview',
        '$filter':f"armRegionName eq '{region}' and armSkuName eq '{instance}' and priceType eq 'Consumption'"})
    url = AZURE+'?'+urlencode(query)
    rows, seen = [], set()
    for _ in range(MAX_PAGES):
        if url in seen:
            raise ValueError('repeated pagination link')
        seen.add(url)
        parsed = urlsplit(url)
        if (parsed.scheme, parsed.netloc, parsed.path) != ('https','prices.azure.com','/api/retail/prices') or parsed.fragment:
            raise ValueError('unexpected Azure pagination destination')
        page = fetch(url)
        for r in page['Items']:
            if (r.get('meterId'),r.get('armRegionName'),r.get('armSkuName'),r.get('currencyCode'),
                    r.get('type'),r.get('unitOfMeasure'),r.get('skuName'),r.get('productName')) != (
                    meter,region,instance,'USD','Consumption','1 Hour',spec['sku_name'],spec['product_name']):
                continue
            if ('spot' in r['skuName'].casefold()) != spec['spot'] or 'low priority' in r['skuName'].casefold():
                raise ValueError('Azure purchasing model mismatch')
            if amount(r.get('tierMinimumUnits')) != 0:
                raise ValueError('tiered Azure pricing unsupported')
            rows.append((epoch(r['effectiveStartDate']), amount(r['retailPrice'])))
        url = page.get('NextPageLink')
        if not url:
            return latest(rows, now)
    raise ValueError('pricing pagination limit')


def gcp_price(spec, now, fetch=get_json, token=None):
    if token is None:
        import google.auth
        from google.auth.transport.requests import Request as AuthRequest
        credentials, _ = google.auth.default(scopes=['https://www.googleapis.com/auth/cloud-billing.readonly'])
        credentials.refresh(AuthRequest())
        token = credentials.token
    if not token:
        raise ValueError('GCP credentials required')
    service = label(spec['service'])
    components = spec['components']
    if not isinstance(components, list) or not 1 <= len(components) <= 32:
        raise ValueError('explicit billable components required')
    pins = {}
    for component in components:
        sku = label(component['sku'])
        qty = amount(component['quantity'])
        if sku in pins or not qty or component['unit'] not in ('h','GiBy.h'):
            raise ValueError('invalid or duplicate billing component')
        pins[sku] = (qty, component['unit'])
    found, seen = {}, set()
    params = dict(currencyCode='USD', pageSize=500)
    for _ in range(MAX_PAGES):
        page=fetch(GCP+service+'/skus?'+urlencode(params), {'Authorization':'Bearer '+token})
        for r in page['skus']:
            sku = r['skuId']
            if sku not in pins:
                continue
            if sku in found:
                raise ValueError('duplicate SKU')
            if spec['cloud_region'] not in r['serviceRegions'] or r['category']['usageType'] != ('Preemptible' if spec['spot'] else 'OnDemand'):
                raise ValueError('GCP SKU scope or usage mismatch')
            qty, unit = pins[sku]
            rates = []
            for info in r['pricingInfo']:
                at = epoch(info['effectiveTime'])
                if at > now:
                    continue
                expression = info['pricingExpression']
                tiers = expression['tieredRates']
                if expression['usageUnit'] != unit or len(tiers)!=1 or amount(tiers[0]['startUsageAmount']) != 0:
                    raise ValueError('unsupported GCP unit or tier')
                price = tiers[0]['unitPrice']
                if price['currencyCode'] != 'USD':
                    raise ValueError('unexpected currency')
                nanos = integer(price.get('nanos',0),0,999999999)
                rates.append((at, (amount(price.get('units','0'))+Decimal(nanos)/1000000000)*qty))
            found[sku]=latest(rates,now)
        token_next=page.get('nextPageToken')
        if not token_next:
            break
        if token_next in seen:
            raise ValueError('repeated pagination token')
        seen.add(token_next)
        params['pageToken']=token_next
    else:
        raise ValueError('pricing pagination limit')
    if set(found)!=set(pins):
        raise ValueError('missing pinned billing components')
    return max(t for t,_ in found.values()), sum(p for _,p in found.values())


class CloudQuotes:
    def __init__(self, store, collectors=None):
        self.store = store
        self.intelligence = Intelligence(store)
        self.b = self.intelligence.b
        self.collectors = collectors if collectors is not None else {
            'aws':aws_price,'azure':azure_price,'gcp':gcp_price}
        with store.tx() as c:
            c.execute("""CREATE TABLE IF NOT EXISTS cloud_price_pin(
                offer TEXT PRIMARY KEY REFERENCES burst_offer(id),spec TEXT NOT NULL)""")
            c.execute("""CREATE TABLE IF NOT EXISTS cloud_price(
                offer TEXT NOT NULL REFERENCES cloud_price_pin(offer),observed INTEGER NOT NULL,
                effective INTEGER NOT NULL,instance_rate INTEGER NOT NULL,rate INTEGER NOT NULL,
                reference TEXT NOT NULL, PRIMARY KEY(offer,observed))""")

    def pin(self, offer, *, spec):
        offer=label(offer)
        if not isinstance(spec,dict) or len(canonical(spec)) > 32768:
            raise ValueError('invalid provider mapping')
        integer(spec['gpu_count'],1,128)
        label(spec['cloud_region'])
        if spec['provider'] not in self.collectors or type(spec['spot']) is not bool:
            raise ValueError('unsupported provider or purchasing model')
        # Explicit opt-in is required. The deployment's catalog must be USD.
        if spec.get('currency')!='USD':
            raise ValueError('USD catalog attestation required')
        with self.store.tx() as c:
            catalog=self._offer(c,offer)
            for key in ('provider','region','sku','memory','spot'):
                if spec[key]!=catalog[key]:
                    raise ValueError('mapping does not match approved offer')
            if not catalog['resource'].endswith('/gpu'):
                raise ValueError('only full GPU resource offers supported')
            old=c.execute('SELECT spec FROM cloud_price_pin WHERE offer=?',(offer,)).fetchone()
            encoded=canonical(spec)
            if old and old['spec']!=encoded:
                raise ValueError('pricing mapping immutable; use new offer')
            c.execute('INSERT OR IGNORE INTO cloud_price_pin VALUES (?,?)',(offer,encoded))

    @staticmethod
    def _offer(c,offer):
        row=c.execute('SELECT * FROM burst_offer WHERE id=? AND id NOT IN (SELECT id FROM burst_retired_offer)',(offer,)).fetchone()
        if not row:
            raise ValueError('unknown or retired offer')
        return row

    def sample(self, offer, *, now=None):
        offer=label(offer)
        started=int(time.time()) if now is None else now
        integer(started,0,MAX_TIME)
        with self.store.tx() as c:
            self._offer(c,offer)
            pin=c.execute('SELECT spec FROM cloud_price_pin WHERE offer=?',(offer,)).fetchone()
            if not pin:
                raise ValueError('offer has no provider mapping')
            spec=json.loads(pin['spec'])
        effective, hourly=self.collectors[spec['provider']](spec,started)
        observed=int(time.time()) if now is None else now
        integer(observed,started,min(MAX_TIME,started+300))
        integer(effective,0,started)
        instance_rate,rate=micros(hourly),micros(hourly,spec['gpu_count'])
        ref=digest(dict(spec=spec,effective=effective,hourly_usd=str(hourly)))
        values=(offer,observed,effective,instance_rate,rate,ref)
        with self.store.tx() as c:
            self._offer(c,offer)
            old=c.execute('SELECT * FROM cloud_price WHERE offer=? ORDER BY observed DESC LIMIT 1',(offer,)).fetchone()
            if old and (observed<=old['observed'] or effective<old['effective']):
                if tuple(old)==values:
                    return dict(old)
                raise ValueError('stale or conflicting price observation')
            c.execute('INSERT INTO cloud_price VALUES (?,?,?,?,?,?)',values)
            c.execute('DELETE FROM cloud_price WHERE offer=? AND observed NOT IN (SELECT observed FROM cloud_price WHERE offer=? ORDER BY observed DESC LIMIT 256)',(offer,offer))
            return dict(c.execute('SELECT * FROM cloud_price WHERE offer=? AND observed=?',(offer,observed)).fetchone())

    def refresh(self, *, limit=20, after=None, now=None):
        # Stable bounded worklist. Failure of one provider must not suppress
        # observations from others, nor produce a synthetic zero price.
        integer(limit,1,100)
        after='' if after is None else label(after)
        with self.store.tx() as c:
            offers=[r[0] for r in c.execute('''SELECT offer FROM cloud_price_pin
                WHERE offer>? AND offer NOT IN (SELECT id FROM burst_retired_offer)
                ORDER BY offer LIMIT ?''',(after,limit+1))]
        results=[]
        for offer in offers[:limit]:
            try:
                results.append(dict(offer=offer,price=self.sample(offer,now=now)))
            except Exception:
                results.append(dict(offer=offer,error='collection_rejected'))
        return dict(results=results,next_after=offers[limit-1] if len(offers)>limit else None)

    def catalog(self, *, now, max_age=300):
        integer(now,0,MAX_TIME);integer(max_age,1,3600)
        with self.store.tx() as c:
            result=[]
            for p in c.execute('SELECT * FROM cloud_price_pin ORDER BY offer').fetchall():
                try:
                    o=self._offer(c,p['offer'])
                except ValueError:
                    continue
                row=c.execute('SELECT * FROM cloud_price WHERE offer=? AND observed<=? ORDER BY observed DESC LIMIT 1',(p['offer'],now)).fetchone()
                result.append(dict(offer=p['offer'],provider=o['provider'],region=o['region'],
                    sku=o['sku'],gpu_count=json.loads(p['spec'])['gpu_count'],approved_rate=o['rate'],
                    price=dict(row) if row else None,fresh=bool(row and now-row['observed']<=max_age),
                    availability=None))
            return result

    def rank(self, tenant, *, now, max_age=300, **request):
        tenant=label(tenant);integer(now,0,MAX_TIME);integer(max_age,1,3600)
        req=self.b._request(**request)
        with self.store.tx() as c:
            plan=self.b._forecast(c,tenant,req,now)
            ranked=[];unknown=[]
            for o in plan['offers']:
                price=c.execute("""SELECT p.*,pin.spec FROM cloud_price p JOIN cloud_price_pin pin ON pin.offer=p.offer
                    WHERE p.offer=? AND p.observed BETWEEN ? AND ? ORDER BY p.observed DESC LIMIT 1""",
                    (o['offer'],max(0,now-max_age),now)).fetchone()
                if not price:
                    unknown.append(dict(o,reason='no_fresh_provider_price'));continue
                shape=json.loads(price['spec'])['gpu_count']
                instances=(o['count']+shape-1)//shape
                charge=instances*price['instance_rate']*(req['end']-now)
                if charge>req['max_charge']:
                    unknown.append(dict(o,reason='provider_estimate_exceeds_budget',provider_charge=charge));continue
                ranked.append(dict(o,instances=instances,billed_gpus=instances*shape,
                    provider_charge=charge,conservative_charge=max(charge,o['estimated_charge']),
                    observed=price['observed'],availability=None))
            ranked.sort(key=lambda x:(x['conservative_charge'],x['spot'],x['ready_by'],x['offer']))
            return dict(advisory_only=True,local=plan['local'],ranked=ranked,unverified=unknown)

    def publish(self, offer, *, available, capacity_observed, capacity_reference, now, max_age=300):
        """Join an independent operator capacity attestation; never infer supply from price."""
        offer=label(offer);capacity_reference=label(capacity_reference)
        integer(now,0,MAX_TIME);integer(max_age,1,3600)
        integer(capacity_observed,max(0,now-max_age),now);integer(available,0,100000)
        with self.store.tx() as c:
            self._offer(c,offer)
            p=c.execute("""SELECT p.*,pin.spec FROM cloud_price p JOIN cloud_price_pin pin ON pin.offer=p.offer
                WHERE p.offer=? AND p.observed BETWEEN ? AND ? ORDER BY p.observed DESC LIMIT 1""",
                (offer,max(0,now-max_age),now)).fetchone()
            if not p:
                raise ValueError('fresh price required')
            # Existing Intelligence forecasts per GPU, not per VM. Multi-GPU
            # instances must use whole-instance rank until that contract evolves.
            if json.loads(p['spec'])['gpu_count']!=1:
                raise ValueError('multi-GPU price requires whole-instance advisory')
            observed=min(capacity_observed,p['observed'])
            # Atomically retire-check, validate capacity, and publish via the
            # same quote invariants used by Intelligence.quote.
            catalog=self._offer(c,offer)
            if available>catalog['max_count']:
                raise ValueError('capacity exceeds approved offer')
            reference='cloud-'+digest([p['reference'],p['observed'],capacity_reference,capacity_observed])
            old=c.execute('SELECT observed,rate,available,reference FROM offer_quote WHERE offer=? ORDER BY observed DESC LIMIT 1',(offer,)).fetchone()
            row=(observed,p['rate'],available,reference)
            if old and observed<=old['observed']:
                if tuple(old)==row:
                    return {'published':False,'observed':observed}
                raise ValueError('stale or conflicting joined quote')
            c.execute('INSERT INTO offer_quote VALUES (?,?,?,?,?)',(offer,*row))
            c.execute('DELETE FROM offer_quote WHERE offer=? AND observed NOT IN (SELECT observed FROM offer_quote WHERE offer=? ORDER BY observed DESC LIMIT 256)',(offer,offer))
            return {'published':True,'observed':observed}


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--db',required=True);p.add_argument('--request',required=True)
    p.add_argument('action',choices=('pin','sample','refresh','catalog','rank','publish'))
    args=p.parse_args()
    try:
        data=json.loads(Path(args.request).read_text())
        data.pop('now',None)
        if args.action not in ('pin','sample','refresh'):
            data['now']=int(time.time())
        result=getattr(CloudQuotes(Capacity(Path(args.db))),args.action)(**data)
        print(json.dumps(result if result is not None else {'accepted':True}))
    except Exception:
        print('cloud pricing operation rejected; inspect protected operator configuration',file=sys.stderr)
        return 1
    return 0


if __name__=='__main__':
    sys.exit(main())
