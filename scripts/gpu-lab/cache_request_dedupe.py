"""Bounded durable request identity ledger, not exactly-once execution."""
import sqlite3,hashlib
class Ledger:
    def __init__(self,path):
        self.path=path
        with sqlite3.connect(path) as db:db.execute("CREATE TABLE IF NOT EXISTS requests(tenant TEXT,id TEXT,digest TEXT,expires INTEGER,PRIMARY KEY(tenant,id))")
    def claim(self,tenant,id,payload,now,ttl=300):
        if not isinstance(payload,bytes) or len(payload)>1048576 or type(ttl) is not int or not 1<=ttl<=86400:raise ValueError("invalid request")
        digest=hashlib.sha256(payload).hexdigest()
        with sqlite3.connect(self.path) as db:
            db.execute("BEGIN IMMEDIATE")
            db.execute("DELETE FROM requests WHERE expires<=?",(now,))
            row=db.execute("SELECT digest FROM requests WHERE tenant=? AND id=?",(tenant,id)).fetchone()
            if row:return "duplicate" if row[0]==digest else "conflict"
            if db.execute("SELECT COUNT(*) FROM requests").fetchone()[0]>=100000:return "full"
            db.execute("INSERT INTO requests VALUES(?,?,?,?)",(tenant,id,digest,now+ttl));return "new"
