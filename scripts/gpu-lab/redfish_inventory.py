"""Discover Redfish systems without changing server state."""
import json
import ssl
import urllib.request
import urllib.parse
from cache_transfer import NoRedirect

def inventory(origin, token, timeout=15):
    u=urllib.parse.urlsplit(origin)
    if u.scheme!="https" or not u.hostname or u.username or u.password or u.path not in ("","/") or u.query or u.fragment:
        raise ValueError("invalid Redfish origin")
    base="https://"+u.netloc
    opener=urllib.request.build_opener(urllib.request.ProxyHandler({}),NoRedirect(),urllib.request.HTTPSHandler(context=ssl.create_default_context()))
    def get(path):
        if not isinstance(path,str) or not path.startswith("/redfish/v1/") or "\\" in path:
            raise ValueError("invalid Redfish path")
        req=urllib.request.Request(base+path,headers={"X-Auth-Token":token,"Accept":"application/json"})
        with opener.open(req,timeout=timeout) as r:
            raw=r.read(4*1024*1024+1)
        if len(raw)>4*1024*1024:raise ValueError("oversized response")
        return json.loads(raw)
    collection=get("/redfish/v1/Systems")
    members=collection.get("Members",[])
    if len(members)>256 or collection.get("Members@odata.nextLink"):
        raise ValueError("inventory exceeds supported collection bounds")
    return [get(m["@odata.id"]) for m in members]
