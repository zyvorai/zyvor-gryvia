"""SQLite cache backend with transactional logical byte quotas."""
import hashlib
import sqlite3
import time
from threading import RLock

class SQLiteCache:
    def __init__(self,path,capacity,tenant_capacity,ttl_seconds=None,clock=time.time):
        if ttl_seconds is not None and not 0<ttl_seconds<=31536000:raise ValueError('invalid TTL')
        self.ttl_seconds=ttl_seconds
        self.clock=clock
        if type(capacity) is not int or type(tenant_capacity) is not int or not 0<tenant_capacity<=capacity:
            raise ValueError("invalid quotas")
        self.capacity=capacity
        self.tenant_capacity=tenant_capacity
        self.lock=RLock()
        self.db=sqlite3.connect(path,check_same_thread=False)
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.execute("CREATE TABLE IF NOT EXISTS entries (tenant TEXT, digest TEXT, data BLOB NOT NULL, touched INTEGER NOT NULL, PRIMARY KEY(tenant,digest))")
        if 'expires' not in [row[1] for row in self.db.execute('PRAGMA table_info(entries)')]:
            self.db.execute('ALTER TABLE entries ADD COLUMN expires REAL')
        self.db.commit()
    def _size(self,tenant=None):
        if tenant is None:return self.db.execute("SELECT coalesce(sum(length(data)),0) FROM entries").fetchone()[0]
        return self.db.execute("SELECT coalesce(sum(length(data)),0) FROM entries WHERE tenant=?",(tenant,)).fetchone()[0]
    def _tick(self):
        return self.db.execute("SELECT coalesce(max(touched),0)+1 FROM entries").fetchone()[0]
    def _evict(self,tenant=None):
        if tenant is None:
            self.db.execute("DELETE FROM entries WHERE rowid=(SELECT rowid FROM entries ORDER BY touched,rowid LIMIT 1)")
        else:
            self.db.execute("DELETE FROM entries WHERE rowid=(SELECT rowid FROM entries WHERE tenant=? ORDER BY touched,rowid LIMIT 1)",(tenant,))
    def put(self,tenant,data):
        if not isinstance(tenant,str) or not tenant or len(tenant)>256 or not isinstance(data,bytes) or not 0<len(data)<=self.tenant_capacity:
            raise ValueError("invalid entry")
        digest=hashlib.sha256(data).hexdigest()
        with self.lock,self.db:
            self.db.execute("BEGIN IMMEDIATE")
            self.db.execute("DELETE FROM entries WHERE expires<=?",(self.clock(),))
            self.db.execute("DELETE FROM entries WHERE tenant=? AND digest=?",(tenant,digest))
            while self._size(tenant)+len(data)>self.tenant_capacity:self._evict(tenant)
            while self._size()+len(data)>self.capacity:self._evict()
            self.db.execute("INSERT INTO entries (tenant,digest,data,touched,expires) VALUES (?,?,?,?,?)",(tenant,digest,data,self._tick(),None if self.ttl_seconds is None else self.clock()+self.ttl_seconds))
        return digest
    def get(self,tenant,digest):
        with self.lock,self.db:
            self.db.execute("BEGIN IMMEDIATE")
            self.db.execute("DELETE FROM entries WHERE expires<=?",(self.clock(),))
            row=self.db.execute("SELECT data FROM entries WHERE tenant=? AND digest=?",(tenant,digest)).fetchone()
            if row is None:return None
            if hashlib.sha256(row[0]).hexdigest()!=digest:
                self.db.execute("DELETE FROM entries WHERE tenant=? AND digest=?",(tenant,digest))
                return None
            self.db.execute("UPDATE entries SET touched=? WHERE tenant=? AND digest=?",(self._tick(),tenant,digest))
            return row[0]
    def metrics(self):
        with self.lock:
            count,size=self.db.execute("SELECT count(*),coalesce(sum(length(data)),0) FROM entries").fetchone()
            return f"# TYPE gryvia_cache_entries gauge\ngryvia_cache_entries {count}\n# TYPE gryvia_cache_bytes gauge\ngryvia_cache_bytes {size}\n"
    def close(self):
        with self.lock:self.db.close()
