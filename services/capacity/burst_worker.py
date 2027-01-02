"""Reconcile durable cloud intents through operator-configured provider adapters.

An adapter is a trusted executable accepting one JSON command on stdin and
returning one JSON result on stdout. It owns provider idempotency, credentials,
independent inventory checks and scheduler integration. No shell is invoked.
"""
import argparse
import json
import os
import sqlite3
import subprocess
import time
import uuid
from pathlib import Path

from bursting import Bursting
from capacity import Capacity, integer
from federated import label


class AdapterError(Exception):
    pass


class ExecutableAdapter:
    def __init__(self, argv, timeout=60):
        if (not isinstance(argv, list) or not argv
                or any(not isinstance(v, str) or not v or '\x00' in v for v in argv)
                or not os.path.isabs(argv[0])):
            raise ValueError('absolute executable path and argument list required')
        self.argv = argv
        self.timeout = integer(timeout, 1, 300)

    def reconcile(self, command):
        try:
            result = subprocess.run(self.argv, input=json.dumps(command).encode(),
                                    stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                    timeout=self.timeout, check=True, shell=False)
            if len(result.stdout) > 65536:
                raise AdapterError('oversized adapter response')
            data = json.loads(result.stdout)
            if not isinstance(data, dict):
                raise AdapterError('invalid adapter response')
            return data
        except (OSError, subprocess.SubprocessError, ValueError, UnicodeError) as exc:
            # Never log provider output, credentials or SDK error messages.
            raise AdapterError('adapter invocation failed') from exc


class BurstWorker:
    def __init__(self, bursting, adapters, *, clock=None, lease_seconds=360,
                 base_delay=5, max_delay=300):
        self.bursting = bursting
        self.store = bursting.store
        self.adapters = dict(adapters)
        for provider in self.adapters:
            label(provider)
        self.clock = clock or (lambda: int(time.time()))
        self.lease = integer(lease_seconds, 1, 3600)
        self.base = integer(base_delay, 1, 3600)
        self.maximum = integer(max_delay, self.base, 86400)
        with self.store.tx() as c:
            c.execute('''CREATE TABLE IF NOT EXISTS burst_worker_attempt(
                command_id TEXT PRIMARY KEY, attempts INTEGER NOT NULL,
                retry_at INTEGER NOT NULL, lease_until INTEGER NOT NULL,
                owner TEXT NOT NULL, outcome TEXT NOT NULL)''')

    def _claim(self, command_id, now):
        token = uuid.uuid4().hex
        with self.store.tx() as c:
            old = c.execute('SELECT * FROM burst_worker_attempt WHERE command_id=?',
                            (command_id,)).fetchone()
            if old and (old['retry_at'] > now or old['lease_until'] > now):
                return None
            attempts = old['attempts'] + 1 if old else 1
            c.execute('''INSERT INTO burst_worker_attempt VALUES (?,?,?,?,?,?)
                ON CONFLICT(command_id) DO UPDATE SET attempts=excluded.attempts,
                retry_at=excluded.retry_at,lease_until=excluded.lease_until,
                owner=excluded.owner,outcome=excluded.outcome''',
                      (command_id, attempts, now, now+self.lease, token, 'running'))
            return token, attempts

    def _finish(self, command_id, token, attempts, outcome, now):
        delay = min(self.maximum, self.base * 2**min(attempts-1, 20))
        with self.store.tx() as c:
            c.execute('''UPDATE burst_worker_attempt SET outcome=?,retry_at=?,lease_until=0
                WHERE command_id=? AND owner=?''',
                      (outcome, now+delay, command_id, token))

    def _apply(self, command, response, now):
        if not isinstance(response, dict) or response.get('command_id') != command['command_id']:
            raise AdapterError('response identity mismatch')
        status = response.get('status')
        tenant, ident, action = command['tenant'], command['id'], command['action']
        b = self.bursting
        if status == 'pending':
            return 'pending'
        if action == 'provision':
            if status == 'ready':
                # Require independent adapter attestations; an opaque instance
                # identifier alone is not sufficient proof of GPU readiness.
                for key in ('provider','region','resource','sku','count','memory'):
                    if type(response.get(key)) is not type(command[key]) or response[key] != command[key]:
                        raise AdapterError('allocation shape mismatch')
                required = command['offer_datasets']
                datasets = response.get('datasets')
                if (response.get('exclusive') is not True or not isinstance(datasets, list)
                        or not all(isinstance(d, str) for d in datasets)
                        or not set(required).issubset(datasets)):
                    raise AdapterError('allocation verification incomplete')
                b.ready(tenant, ident, instance=response['instance'], cluster=response['cluster'],
                        pool=response['pool'], observed=response['observed'], now=now,
                        **{k:response[k] for k in ('node','node_uid','provider_id') if k in response})
            elif status == 'allocated-unready':
                b.allocated_unready(tenant, ident, instance=response['instance'], now=now)
            elif status == 'absent':
                # Adapter must affirm that no in-flight create can subsequently
                # allocate resources. Timeouts are never considered absence.
                if response.get('confirmed_no_allocation') is not True:
                    raise AdapterError('allocation absence unconfirmed')
                b.failed(tenant, ident, confirmed_no_allocation=True, now=now)
            else:
                raise AdapterError('invalid provisioning result')
        elif action == 'checkpoint-and-drain' and status == 'drained':
            if response.get('instance') != command['instance'] or response.get('confirmed_no_workloads') is not True:
                raise AdapterError('drain not verified')
            b.drained(tenant, ident, confirmed_no_workloads=True, now=now)
        elif action == 'terminate' and status == 'absent':
            if response.get('instance') != command['instance'] or response.get('confirmed_absent') is not True:
                raise AdapterError('termination not verified')
            b.terminated(tenant, ident, instance=response['instance'], confirmed_absent=True, now=now)
        else:
            raise AdapterError('invalid command result')
        return 'applied'

    def tick(self, *, limit=100):
        # Poll distinct actions so an unavailable provider cannot block urgent
        # interruption work or an entire command class.
        report = {'applied': 0, 'pending': 0, 'retry': 0, 'skipped': 0}
        self.bursting.reclaim(now=self.clock())
        for action in ('checkpoint-and-drain','terminate','provision'):
            commands = self.bursting.commands(now=self.clock(), limit=limit, action=action)
            for command in commands:
                now = self.clock()
                claim = self._claim(command['command_id'], now)
                if claim is None:
                    report['skipped'] += 1
                    continue
                token, attempts = claim
                outcome = 'retry'
                try:
                    adapter = self.adapters.get(command['provider'])
                    if adapter is None:
                        raise AdapterError('provider not configured')
                    # A delayed command may have passed its create deadline
                    # while earlier adapter invocations were running.
                    if action == 'provision':
                        command['allow_create'] = command['allow_create'] and self.bursting.allow_create(command['tenant'],command['id'],now=now)
                    current = self.bursting.get(command['tenant'], command['id'])
                    if current['state'] != command['state']:
                        raise AdapterError('command superseded')
                    response = adapter.reconcile(command)
                    outcome = self._apply(command, response, self.clock())
                except (AdapterError, ValueError, KeyError, TypeError, sqlite3.Error):
                    # Includes unexpired holds; retry without claiming success.
                    pass
                self._finish(command['command_id'], token, attempts, outcome, self.clock())
                report[outcome] += 1
        return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--db', required=True)
    parser.add_argument('--config', required=True, help='JSON provider -> absolute executable argv')
    parser.add_argument('--interval', type=int, default=10)
    parser.add_argument('--once', action='store_true')
    args = parser.parse_args()
    interval = integer(args.interval, 1, 3600)
    config = json.loads(Path(args.config).read_text())
    if not isinstance(config, dict):
        raise ValueError('provider config must be an object')
    adapters = {provider: ExecutableAdapter(argv) for provider, argv in config.items()}
    worker = BurstWorker(Bursting(Capacity(Path(args.db))), adapters)
    while True:
        print(json.dumps(worker.tick()), flush=True)
        if args.once:
            break
        time.sleep(interval)


if __name__ == '__main__':
    main()
