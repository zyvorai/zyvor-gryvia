"""SQLite capacity reservations with atomic overlap checks."""
import sqlite3
class Ledger:
    def __init__(self,path):
        self.path=path
        with sqlite3.connect(path) as db:
            db.execute("CREATE TABLE IF NOT EXISTS reservations(id TEXT PRIMARY KEY, resource TEXT NOT NULL, tenant TEXT NOT NULL, start INTEGER NOT NULL, end INTEGER NOT NULL)")
            db.execute("CREATE INDEX IF NOT EXISTS reservation_window ON reservations(resource,start,end)")
    def reserve(self,id,resource,tenant,start,end):
        if any(not isinstance(v,str) or not 1<=len(v)<=128 for v in (id,resource,tenant)) or type(start) is not int or type(end) is not int or not 0<=start<end:raise ValueError("invalid reservation")
        with sqlite3.connect(self.path,timeout=10) as db:
            db.execute("BEGIN IMMEDIATE")
            existing=db.execute("SELECT resource,tenant,start,end FROM reservations WHERE id=?",(id,)).fetchone()
            if existing:return existing==(resource,tenant,start,end)
            if db.execute("SELECT 1 FROM reservations WHERE resource=? AND start<? AND end>? LIMIT 1",(resource,end,start)).fetchone():return False
            db.execute("INSERT INTO reservations VALUES(?,?,?,?,?)",(id,resource,tenant,start,end))
            return True
    def cancel(self,id,tenant):
        with sqlite3.connect(self.path) as db:return db.execute("DELETE FROM reservations WHERE id=? AND tenant=?",(id,tenant)).rowcount==1
