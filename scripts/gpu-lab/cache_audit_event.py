"""Structured audit events without arbitrary payload or secret fields."""
import json,datetime,re
def event(actor,tenant,action,resource,outcome):
    fields=dict(actor=actor,tenant=tenant,action=action,resource=resource,outcome=outcome)
    if any(not isinstance(v,str) or not re.fullmatch(r"[a-zA-Z0-9_.:/-]{1,128}",v) for v in fields.values()):raise ValueError("invalid audit field")
    if outcome not in ("allowed","denied","failed","completed"):raise ValueError("invalid outcome")
    return json.dumps(dict(fields,timestamp=datetime.datetime.now(datetime.timezone.utc).isoformat()),sort_keys=True)
