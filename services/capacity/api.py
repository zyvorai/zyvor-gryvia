"""Authenticated, single-node capacity API. Deploy behind TLS."""
import hmac
import json
import os
import sqlite3
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from capacity import Capacity, integer
from inference import InferenceLedger
from federated import FederatedCapacity
from bursting import Bursting
from workload_binding import WorkloadBinding
from elasticity import Elasticity
from recovery import Recovery


def identifier(value):
    if not isinstance(value, str) or not 1 <= len(value) <= 128 or not all(c.isascii() and (c.isalnum() or c in '-_.') for c in value):
        raise ValueError('invalid identifier')
    return value


def handler(store, admin, tenants):
    ledger = InferenceLedger(store)
    federation = FederatedCapacity(store)
    bursting = Bursting(store)
    binding = WorkloadBinding(store)
    elasticity = Elasticity(store)
    recovery = Recovery(store)
    class API(BaseHTTPRequestHandler):
        def reply(self, status, payload):
            data = json.dumps(payload, separators=(',', ':')).encode()
            self.send_response(status)
            self.send_header('Content-Type', 'application/json')
            self.send_header('Content-Length', str(len(data)))
            self.send_header('Cache-Control', 'no-store')
            self.end_headers()
            self.wfile.write(data)

        def do_GET(self):
            if self.path == '/healthz':
                self.reply(200, {'status': 'ok'})
            else:
                self.reply(404, {'error': 'not found'})

        def do_POST(self):
            token = self.headers.get('Authorization', '').removeprefix('Bearer ')
            is_admin = hmac.compare_digest(token.encode(), admin.encode())
            tenant = next((name for name, secret in tenants.items() if hmac.compare_digest(token.encode(), secret.encode())), None)
            if not is_admin and tenant is None:
                return self.reply(401, {'error': 'unauthorized'})
            try:
                size = integer(int(self.headers.get('Content-Length', '0')), 1, 65536)
                if self.headers.get_content_type() != 'application/json':
                    return self.reply(415, {'error': 'JSON required'})
                body = json.loads(self.rfile.read(size))
                if not isinstance(body, dict):
                    raise ValueError('object required')
                if self.path in ('/v1/gpus', '/v1/tenants'):
                    if not is_admin:
                        return self.reply(403, {'error': 'forbidden'})
                    name = identifier(body['id'])
                    if self.path.endswith('/gpus'):
                        store.register_gpu(name, body['memory'], body.get('shares', 1000), body.get('rate', 0))
                    else:
                        store.register_tenant(name, body['memory'], body['shares'])
                    return self.reply(201, {'id': name})
                if self.path in ('/v1/federation/pools', '/v1/federation/policies'):
                    if not is_admin:
                        return self.reply(403, {'error': 'forbidden'})
                    if self.path.endswith('/pools'):
                        federation.observe(**body, now=int(time.time()))
                    else:
                        federation.policy(**body)
                    return self.reply(201, {'registered': True})
                if self.path.startswith('/v1/recovery/'):
                    if not is_admin:
                        return self.reply(403, {'error': 'forbidden'})
                    action = self.path.rsplit('/',1)[-1]
                    if action == 'incidents':
                        return self.reply(200, {'incidents': recovery.incidents()})
                    if action == 'quarantine':
                        return self.reply(200, recovery.quarantine(now=int(time.time()),**body))
                    if action == 'clear':
                        return self.reply(200, recovery.clear(now=int(time.time()),**body))
                    if action == 'register':
                        recovery.register(**body)
                        return self.reply(201, {'registered': True})
                    # Archive paths and cloud credentials are local-supervisor
                    # inputs; never accept them via the network API.
                    return self.reply(404, {'error': 'not found'})
                if self.path.startswith('/v1/elasticity/'):
                    action = self.path.rsplit('/',1)[-1]
                    if action not in ('forecast','rightsize') and not is_admin:
                        return self.reply(403, {'error': 'forbidden'})
                    owner = identifier(body['tenant']) if is_admin else tenant
                    if 'tenant' in body and body['tenant'] != owner:
                        return self.reply(403, {'error': 'forbidden'})
                    profile = identifier(body['profile'])
                    params = {k:v for k,v in body.items() if k not in ('tenant','profile')}
                    now = int(time.time())
                    if action == 'policy':
                        elasticity.policy(owner,profile,**params)
                        return self.reply(201, {'registered': True})
                    if action == 'sample':
                        elasticity.sample(owner,profile,now=now,**params)
                        return self.reply(200, {'recorded': True})
                    if action == 'forecast':
                        return self.reply(200, elasticity.forecast(owner,profile,now=now))
                    if action == 'benchmark':
                        elasticity.benchmark(owner,profile,now=now,**params)
                        return self.reply(200, {'recorded': True})
                    if action == 'rightsize':
                        return self.reply(200, elasticity.rightsize(owner,profile,now=now,**params))
                    if action == 'approve':
                        return self.reply(200, elasticity.approve(owner,profile,body['proposal'],now=now))
                    return self.reply(404, {'error': 'not found'})
                if self.path.startswith('/v1/workload/'):
                    action = self.path.rsplit('/',1)[-1]
                    if action != 'get' and not is_admin:
                        return self.reply(403, {'error': 'forbidden'})
                    if action == 'node':
                        binding.node(**body)
                        return self.reply(201, {'registered': True})
                    if action == 'namespace':
                        binding.namespace(**body)
                        return self.reply(201, {'registered': True})
                    owner = identifier(body['tenant']) if is_admin else tenant
                    if 'tenant' in body and body['tenant'] != owner:
                        return self.reply(403, {'error': 'forbidden'})
                    hold = identifier(body['hold'])
                    if action == 'get':
                        return self.reply(200, binding.get(owner,hold))
                    params = {k:v for k,v in body.items() if k not in ('tenant','hold')}
                    if action == 'prepare':
                        return self.reply(200, binding.prepare(owner,hold,now=int(time.time()),**params))
                    if action == 'submitted':
                        return self.reply(200, binding.submitted(owner,hold,**params))
                    if action == 'finished':
                        return self.reply(200, binding.finished(owner,hold,**params))
                    return self.reply(404, {'error': 'not found'})
                if self.path.startswith('/v1/burst/'):
                    action = self.path.rsplit('/',1)[-1]
                    if action not in ('forecast','get') and not is_admin:
                        return self.reply(403, {'error': 'forbidden'})
                    now = int(time.time())
                    if action == 'offer':
                        bursting.offer(**body)
                        return self.reply(201, {'registered': True})
                    if action == 'retire':
                        bursting.retire(identifier(body['id']))
                        return self.reply(200, {'retired': True})
                    if action == 'commands':
                        return self.reply(200, {'commands': bursting.commands(now=now,**body)})
                    if action == 'reclaim':
                        return self.reply(200, {'draining': bursting.reclaim(now=now)})
                    if action not in ('forecast','get','create','ready','failed','allocated-unready','drain','drained','terminated'):
                        return self.reply(404, {'error': 'not found'})
                    owner = identifier(body['tenant']) if is_admin else tenant
                    if 'tenant' in body and body['tenant'] != owner:
                        return self.reply(403, {'error': 'forbidden'})
                    if action in ('forecast','create'):
                        request = {k:body[k] for k in ('resource','sku','count','memory','start','end','max_charge')}
                        for k in ('regions','datasets','exclude_clusters'):
                            request[k] = body.get(k,[])
                        request['allow_spot'] = body.get('allow_spot',False)
                        if action == 'forecast':
                            return self.reply(200, bursting.forecast(owner,now=now,**request))
                        return self.reply(200, bursting.create(owner,identifier(body['id']),now=now,**request))
                    id = identifier(body['id'])
                    if action == 'get':
                        return self.reply(200, bursting.get(owner,id))
                    params = {k:v for k,v in body.items() if k not in ('tenant','id')}
                    callback = {'ready':bursting.ready,'failed':bursting.failed,
                                'allocated-unready':bursting.allocated_unready,'drain':bursting.drain,
                                'drained':bursting.drained,'terminated':bursting.terminated}[action]
                    return self.reply(200, callback(owner,id,now=now,**params))
                owner = identifier(body['tenant']) if is_admin else tenant
                if 'tenant' in body and body['tenant'] != owner:
                    return self.reply(403, {'error': 'forbidden'})
                if self.path in ('/v1/federation/plan', '/v1/federation/reserve'):
                    request = {k: body[k] for k in ('resource', 'sku', 'count', 'memory', 'start', 'end', 'max_charge')}
                    for k in ('regions', 'datasets', 'exclude_clusters'):
                        request[k] = body.get(k, [])
                    now = int(time.time())
                    if self.path.endswith('/plan'):
                        return self.reply(200, federation.plan(owner, now=now, **request))
                    return self.reply(200, federation.reserve(owner, identifier(body['id']), now=now, **request))
                if self.path == '/v1/federation/get':
                    return self.reply(200, federation.get(owner, identifier(body['id'])))
                if self.path == '/v1/federation/cancel':
                    return self.reply(200, federation.cancel(owner, identifier(body['id']), now=int(time.time())))
                if self.path == '/v1/inference/events':
                    if not is_admin:
                        return self.reply(403, {'error': 'forbidden'})
                    ledger.record(owner, identifier(body['id']), identifier(body['model']), body['timestamp'], body['input_tokens'], body['output_tokens'], body['input_rate'], body['output_rate'])
                    return self.reply(200, {'recorded': True})
                if self.path == '/v1/inference/statements':
                    return self.reply(200, ledger.statement(owner, body['start'], body['end']))
                if self.path == '/v1/reservations':
                    start = integer(body['start'], 0, 10**12)
                    result = store.reserve(identifier(body['id']), owner, body['memory'], body['shares'], start, body['end'])
                    return self.reply(200, result)
                if self.path == '/v1/statements':
                    return self.reply(200, store.statement(owner, body['start'], body['end']))
                return self.reply(404, {'error': 'not found'})
            except (ValueError, KeyError, TypeError, UnicodeError):
                return self.reply(400, {'error': 'invalid request or capacity unavailable'})
            except sqlite3.IntegrityError:
                return self.reply(409, {'error': 'resource conflict'})
            except sqlite3.Error:
                return self.reply(503, {'error': 'storage unavailable'})

        def setup(self):
            super().setup()
            self.connection.settimeout(10)
    return API


def main():
    admin = os.environ['GRYVIA_ADMIN_TOKEN']
    tenants = json.loads(os.environ.get('GRYVIA_TENANT_TOKENS', '{}'))
    if not isinstance(tenants, dict):
        raise ValueError('tenant tokens must be an object')
    for name in tenants:
        identifier(name)
    secrets = [admin, *tenants.values()]
    if any(not isinstance(s, str) or len(s) < 32 for s in secrets) or len(set(secrets)) != len(secrets):
        raise ValueError('tokens must be distinct and at least 32 characters')
    store = Capacity(Path(os.environ.get('GRYVIA_DB', 'capacity.sqlite3')))
    server = ThreadingHTTPServer(('127.0.0.1', int(os.environ.get('GRYVIA_PORT', '8080'))), handler(store, admin, tenants))
    server.serve_forever()

if __name__ == '__main__':
    main()
