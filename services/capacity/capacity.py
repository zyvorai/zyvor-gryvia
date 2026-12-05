"""Transactional GPU capacity reservations; control plane only."""
import sqlite3
from contextlib import contextmanager
from pathlib import Path

MAX = 10**9

def integer(value, low=1, high=MAX):
    if type(value) is not int or not low <= value <= high:
        raise ValueError('invalid integer')
    return value

class Capacity:
    def __init__(self, path: Path):
        self.path = path
        with self.tx() as c:
            c.execute('CREATE TABLE IF NOT EXISTS gpu(id TEXT PRIMARY KEY, memory INTEGER NOT NULL, shares INTEGER NOT NULL, rate INTEGER NOT NULL)')
            c.execute('CREATE TABLE IF NOT EXISTS tenant(id TEXT PRIMARY KEY, memory INTEGER NOT NULL, shares INTEGER NOT NULL)')
            c.execute('CREATE TABLE IF NOT EXISTS lease(id TEXT PRIMARY KEY, tenant TEXT NOT NULL REFERENCES tenant(id), gpu TEXT NOT NULL REFERENCES gpu(id), memory INTEGER NOT NULL, shares INTEGER NOT NULL, start INTEGER NOT NULL, end INTEGER NOT NULL, rate INTEGER NOT NULL)')
            c.execute('CREATE INDEX IF NOT EXISTS lease_window ON lease(gpu,start,end)')
    @contextmanager
    def tx(self):
        c = sqlite3.connect(self.path, timeout=10, isolation_level=None)
        c.row_factory = sqlite3.Row
        try:
            c.execute('PRAGMA foreign_keys=ON')
            c.execute('BEGIN IMMEDIATE')
            yield c
            c.commit()
        except BaseException:
            c.rollback()
            raise
        finally:
            c.close()
    def register_gpu(self, id, memory, shares=1000, rate=0):
        # Rate in microcurrency per full-GPU second; shares in thousandths.
        with self.tx() as c:
            c.execute('INSERT INTO gpu VALUES (?,?,?,?)',(id,integer(memory),integer(shares,1,1000),integer(rate,0)))
    def register_tenant(self,id,memory,shares):
        with self.tx() as c:
            c.execute('INSERT INTO tenant VALUES (?,?,?)',(id,integer(memory),integer(shares)))
    @staticmethod
    def peak(rows,start,end):
        events={start:[0,0],end:[0,0]}
        for r in rows:
            for t,sign in ((max(start,r['start']),1),(min(end,r['end']),-1)):
                e=events.setdefault(t,[0,0]); e[0]+=sign*r['memory']; e[1]+=sign*r['shares']
        m=s=pm=ps=0
        for t,(dm,ds) in sorted(events.items()):
            m+=dm; s+=ds; pm=max(pm,m); ps=max(ps,s)
        return pm,ps
    def reserve(self,id,tenant,memory,shares,start,end):
        integer(memory); integer(shares,1,1000); integer(start,0,10**12); integer(end,start+1,min(start+86400*365,10**12))
        with self.tx() as c:
            old=c.execute('SELECT * FROM lease WHERE id=?',(id,)).fetchone()
            if old:
                if tuple(old[k] for k in ('tenant','memory','shares','start','end')) != (tenant,memory,shares,start,end):
                    raise ValueError('idempotency conflict')
                return dict(old)
            q=c.execute('SELECT * FROM tenant WHERE id=?',(tenant,)).fetchone()
            if not q: raise ValueError('unknown tenant')
            rows=c.execute('SELECT * FROM lease WHERE tenant=? AND start<? AND end>?',(tenant,end,start))
            m,s=self.peak(rows,start,end)
            if m+memory>q['memory'] or s+shares>q['shares']: raise ValueError('tenant quota exceeded')
            candidates=[]
            for gpu in c.execute('SELECT * FROM gpu ORDER BY id').fetchall():
                rows=c.execute('SELECT * FROM lease WHERE gpu=? AND start<? AND end>?',(gpu['id'],end,start))
                m,s=self.peak(rows,start,end)
                if m+memory<=gpu['memory'] and s+shares<=gpu['shares']:
                    candidates.append((gpu['memory']-m-memory,gpu['shares']-s-shares,gpu['id'],gpu['rate']))
            if not candidates: raise ValueError('no available capacity')
            _,_,gpu,rate=min(candidates)
            c.execute('INSERT INTO lease VALUES (?,?,?,?,?,?,?,?)',(id,tenant,gpu,memory,shares,start,end,rate))
            return dict(c.execute('SELECT * FROM lease WHERE id=?',(id,)).fetchone())
    def statement(self,tenant,start,end):
        integer(start,0,10**12); integer(end,start+1,10**12)
        with self.tx() as c:
            rows=c.execute('SELECT * FROM lease WHERE tenant=? AND start<? AND end>? ORDER BY id',(tenant,end,start))
            lines=[]
            for r in rows:
                seconds=min(end,r['end'])-max(start,r['start'])
                lines.append({'lease':r['id'],'gpu_millishare_seconds':seconds*r['shares'],'charge_nanocurrency':seconds*r['shares']*r['rate']})
            return {'tenant':tenant,'lines':lines,'total_nanocurrency':sum(x['charge_nanocurrency'] for x in lines)}
