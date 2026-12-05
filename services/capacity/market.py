"""Single-operator spot market with transactional inventory and fixed-price awards.

This is an internal capacity ledger, not a cloud provider or payment processor.
"""
import json
from capacity import integer


def name(s):
    if not isinstance(s,str) or not 1 <= len(s) <= 128 or not all(c.isascii() and (c.isalnum() or c in '-_.') for c in s):
        raise ValueError('invalid identifier')
    return s


class Market:
    def __init__(self, store):
        self.store=store
        with store.tx() as c:
            c.execute("""CREATE TABLE IF NOT EXISTS market_offer (
                id TEXT PRIMARY KEY, gpu TEXT NOT NULL UNIQUE REFERENCES gpu(id),
                floor INTEGER NOT NULL, expires INTEGER NOT NULL, enabled INTEGER NOT NULL)""")
            c.execute("""CREATE TABLE IF NOT EXISTS market_award (
                id TEXT PRIMARY KEY REFERENCES lease(id), offer TEXT NOT NULL REFERENCES market_offer(id),
                request TEXT NOT NULL)""")

    def publish(self, offer, gpu, floor, expires):
        name(offer); name(gpu); integer(floor,0); integer(expires,1,10**12)
        with self.store.tx() as c:
            c.execute('INSERT INTO market_offer VALUES (?,?,?,?,1)',(offer,gpu,floor,expires))

    def close(self, offer):
        name(offer)
        with self.store.tx() as c:
            c.execute('UPDATE market_offer SET enabled=0 WHERE id=?',(offer,))

    def quote(self, now):
        integer(now,0,10**12)
        with self.store.tx() as c:
            return [dict(r) for r in c.execute(
                'SELECT o.id,o.floor,o.expires,g.memory,g.shares FROM market_offer o JOIN gpu g ON g.id=o.gpu WHERE o.enabled=1 AND o.expires>? ORDER BY o.floor,o.id',(now,))]

    def buy(self, id, tenant, memory, shares, start, end, max_rate, now):
        name(id); name(tenant); integer(memory); integer(shares,1,1000)
        integer(now,0,10**12); integer(start,0,10**12)
        integer(end,start+1,min(start+86400*365,10**12)); integer(max_rate,0)
        request=json.dumps([tenant,memory,shares,start,end,max_rate],separators=(',',':'))
        with self.store.tx() as c:
            old=c.execute('SELECT * FROM market_award WHERE id=?',(id,)).fetchone()
            if old:
                if old['request'] != request: raise ValueError('idempotency conflict')
                return dict(c.execute('SELECT * FROM lease WHERE id=?',(id,)).fetchone())
            if start < now: raise ValueError('cannot buy past capacity')
            q=c.execute('SELECT * FROM tenant WHERE id=?',(tenant,)).fetchone()
            if not q: raise ValueError('unknown tenant')
            m,s=self.store.peak(c.execute('SELECT * FROM lease WHERE tenant=? AND start<? AND end>?',(tenant,end,start)),start,end)
            if m+memory>q['memory'] or s+shares>q['shares']: raise ValueError('quota exceeded')
            offers=c.execute('SELECT o.id,o.gpu,o.floor,g.memory,g.shares FROM market_offer o JOIN gpu g ON g.id=o.gpu WHERE o.enabled=1 AND o.expires>=? AND o.floor<=? ORDER BY o.floor,o.id',(end,max_rate)).fetchall()
            for o in offers:
                m,s=self.store.peak(c.execute('SELECT * FROM lease WHERE gpu=? AND start<? AND end>?',(o['gpu'],end,start)),start,end)
                if m+memory>o['memory'] or s+shares>o['shares']: continue
                c.execute('INSERT INTO lease VALUES (?,?,?,?,?,?,?,?)',(id,tenant,o['gpu'],memory,shares,start,end,o['floor']))
                c.execute('INSERT INTO market_award VALUES (?,?,?)',(id,o['id'],request))
                return dict(c.execute('SELECT * FROM lease WHERE id=?',(id,)).fetchone())
            raise ValueError('no matching offer')
