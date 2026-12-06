"""Best-effort replication to configured HTTPS cache peers."""
import hashlib
import ssl
import urllib.parse
import urllib.request
from cache_transfer import NoRedirect

def replicate(data, peers, quorum, *, timeout=10, send=None):
    if not isinstance(data,bytes) or not 0<len(data)<=64*1024*1024:
        raise ValueError("invalid payload")
    if not 1<=len(peers)<=16 or type(quorum) is not int or not 1<=quorum<=len(peers):
        raise ValueError("invalid quorum")
    endpoints=[]
    seen=set()
    for origin,token in peers:
        u=urllib.parse.urlsplit(origin)
        if u.scheme!="https" or not u.hostname or u.username or u.password or u.path not in ("","/") or u.query or u.fragment:
            raise ValueError("invalid peer origin")
        identity=(u.hostname.lower(),u.port or 443)
        if identity in seen or not isinstance(token,str) or len(token)<32:
            raise ValueError("duplicate peer or invalid token")
        seen.add(identity)
        endpoints.append(("https://"+u.netloc,token))
    digest=hashlib.sha256(data).hexdigest()
    if send is None:
        opener=urllib.request.build_opener(urllib.request.ProxyHandler({}),NoRedirect(),urllib.request.HTTPSHandler(context=ssl.create_default_context()))
        def send(url,token,payload):
            req=urllib.request.Request(url,data=payload,method="PUT",headers={"Authorization":"Bearer "+token,"Content-Type":"application/octet-stream"})
            with opener.open(req,timeout=timeout) as r:
                return r.status==201
    outcomes=[]
    for origin,token in endpoints:
        try:
            ok=send(origin+"/cache/"+digest,token,data) is True
        except (OSError,ValueError):
            ok=False
        outcomes.append({"peer":origin,"acknowledged":ok})
    return {"digest":digest,"quorum_met":sum(x["acknowledged"] for x in outcomes)>=quorum,"peers":outcomes,"durable":False}
