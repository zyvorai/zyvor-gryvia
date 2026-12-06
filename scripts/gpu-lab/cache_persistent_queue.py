"""SQLite durable work queue with atomic claims and expiring leases."""
import sqlite3
import time
import secrets
class DurableQueue:
    def __init__(self,path,clock=time.time):
        self.path=path;self.clock=clock
        with self.connect() as db:
            db.execute("PRAGMA journal_mode=WAL")
            db.execute("CREATE TABLE IF NOT EXISTS jobs (tenant TEXT NOT NULL, id TEXT NOT NULL, payload BLOB NOT NULL, deadline REAL NOT NULL, lease TEXT, until REAL, PRIMARY KEY(tenant,id))")
    def connect(self):
        from contextlib import closing
        return _Connection(self.path)
    def submit(self,tenant,key,payload,deadline):
        import math
        if not all(isinstance(v,str) and 0<len(v)<=256 for v in (tenant,key)) or not isinstance(payload,bytes) or len(payload)>1048576 or not math.isfinite(deadline) or deadline<=self.clock():raise ValueError("invalid job")
        with self.connect() as db:
            db.execute("INSERT INTO jobs(tenant,id,payload,deadline) VALUES(?,?,?,?)",(tenant,key,payload,deadline))
    def claim(self,tenant,ttl=30):
        if not 1<=ttl<=3600:raise ValueError("invalid ttl")
        now=self.clock()
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            db.execute("DELETE FROM jobs WHERE deadline<=?",(now,))
            row=db.execute("SELECT id,payload FROM jobs WHERE tenant=? AND (lease IS NULL OR until<=?) ORDER BY deadline,id LIMIT 1",(tenant,now)).fetchone()
            if row is None:return None
            lease=secrets.token_hex(32)
            db.execute("UPDATE jobs SET lease=?,until=? WHERE tenant=? AND id=?",(lease,now+ttl,tenant,row[0]))
            return row[0],row[1],lease
    def finish(self,tenant,key,lease,success):
        with self.connect() as db:
            sql="DELETE FROM jobs" if success else "UPDATE jobs SET lease=NULL,until=NULL"
            return db.execute(sql+" WHERE tenant=? AND id=? AND lease=? AND until>? AND deadline>?",(tenant,key,lease,self.clock(),self.clock())).rowcount==1
class _Connection:
    def __init__(self,path):self.db=sqlite3.connect(path,timeout=10)
    def __enter__(self):return self.db
    def __exit__(self,*args):
        try:return self.db.__exit__(*args)
        finally:self.db.close()
