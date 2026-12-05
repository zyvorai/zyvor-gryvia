"""Idempotent inference usage ledger. Inputs must come from a trusted serving adapter."""
from capacity import integer

class InferenceLedger:
    def __init__(self, store):
        self.store = store
        with store.tx() as c:
            c.execute('''CREATE TABLE IF NOT EXISTS inference_usage (
                tenant TEXT NOT NULL REFERENCES tenant(id), event TEXT NOT NULL,
                model TEXT NOT NULL, timestamp INTEGER NOT NULL,
                input_tokens INTEGER NOT NULL, output_tokens INTEGER NOT NULL,
                input_rate INTEGER NOT NULL, output_rate INTEGER NOT NULL,
                PRIMARY KEY(tenant,event))''')
            c.execute('CREATE INDEX IF NOT EXISTS inference_window ON inference_usage(tenant,timestamp)')
    def record(self, tenant, event, model, timestamp, input_tokens, output_tokens, input_rate, output_rate):
        for value in (tenant,event,model):
            if not isinstance(value,str) or not 1 <= len(value) <= 128:
                raise ValueError('invalid identifier')
        integer(timestamp,0,10**12)
        for value in (input_tokens,output_tokens,input_rate,output_rate): integer(value,0)
        values=(tenant,event,model,timestamp,input_tokens,output_tokens,input_rate,output_rate)
        with self.store.tx() as c:
            old=c.execute('SELECT * FROM inference_usage WHERE tenant=? AND event=?',(tenant,event)).fetchone()
            if old:
                if tuple(old)!=values: raise ValueError('idempotency conflict')
                return
            c.execute('INSERT INTO inference_usage VALUES (?,?,?,?,?,?,?,?)',values)
    def statement(self,tenant,start,end):
        integer(start,0,10**12); integer(end,start+1,10**12)
        # Rates are nanocurrency per token, fixed at ingestion.
        with self.store.tx() as c:
            rows=c.execute('SELECT * FROM inference_usage WHERE tenant=? AND timestamp>=? AND timestamp<? ORDER BY timestamp,event',(tenant,start,end))
            totals={}
            for r in rows:
                t=totals.setdefault(r['model'],{'input_tokens':0,'output_tokens':0,'charge_nanocurrency':0})
                t['input_tokens']+=r['input_tokens']; t['output_tokens']+=r['output_tokens']
                t['charge_nanocurrency']+=r['input_tokens']*r['input_rate']+r['output_tokens']*r['output_rate']
            return {'tenant':tenant,'models':totals,'total_nanocurrency':sum(t['charge_nanocurrency'] for t in totals.values())}
