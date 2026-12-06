"""Immutable model revision registry with tenant-scoped aliases."""
import sqlite3,re
class Registry:
    def __init__(self,path):
        self.path=path
        with sqlite3.connect(path) as db:
            db.execute("CREATE TABLE IF NOT EXISTS models(tenant TEXT,name TEXT,revision TEXT,digest TEXT,PRIMARY KEY(tenant,name,revision))")
    def register(self,tenant,name,revision,digest):
        if any(not isinstance(x,str) or not 1<=len(x)<=128 for x in (tenant,name,revision)) or not re.fullmatch("[a-f0-9]{64}",digest):raise ValueError("invalid identity")
        with sqlite3.connect(self.path) as db:
            db.execute("BEGIN IMMEDIATE")
            db.execute("INSERT OR IGNORE INTO models VALUES(?,?,?,?)",(tenant,name,revision,digest))
            return db.execute("SELECT digest FROM models WHERE tenant=? AND name=? AND revision=?",(tenant,name,revision)).fetchone()[0]==digest
    def resolve(self,tenant,name,revision):
        with sqlite3.connect(self.path) as db:
            row=db.execute("SELECT digest FROM models WHERE tenant=? AND name=? AND revision=?",(tenant,name,revision)).fetchone()
            return row[0] if row else None
