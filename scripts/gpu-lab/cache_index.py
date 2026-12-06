"""Persistent bounded identity index, one database per tenant."""
import re
import sqlite3
from threading import RLock

class CacheIndex:
    def __init__(self,path,max_entries=100000):
        if type(max_entries) is not int or not 1<=max_entries<=1000000:raise ValueError("invalid capacity")
        self.limit=max_entries
        self.lock=RLock()
        self.db=sqlite3.connect(path,check_same_thread=False)
        self.db.execute("CREATE TABLE IF NOT EXISTS idx (key TEXT PRIMARY KEY,digest TEXT NOT NULL)")
        self.db.commit()
    def __setitem__(self,key,digest):
        if any(not isinstance(v,str) or not re.fullmatch("[0-9a-f]{64}",v) for v in (key,digest)):raise ValueError("invalid identity")
        with self.lock,self.db:
            self.db.execute("BEGIN IMMEDIATE")
            self.db.execute("DELETE FROM idx WHERE key=?",(key,))
            self.db.execute("INSERT INTO idx VALUES (?,?)",(key,digest))
            self.db.execute("DELETE FROM idx WHERE rowid IN (SELECT rowid FROM idx ORDER BY rowid LIMIT max(0,(SELECT count(*) FROM idx)-?))",(self.limit,))
    def get(self,key,default=None):
        with self.lock:
            row=self.db.execute("SELECT digest FROM idx WHERE key=?",(key,)).fetchone()
            return row[0] if row else default
    def close(self):
        with self.lock:self.db.close()
