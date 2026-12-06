"""Loopback gateway entrypoint; terminate TLS at a trusted reverse proxy."""
import argparse,json
from pathlib import Path
from cache_gateway_http import serve
from cache_gateway_upstream import adapter
from cache_rate_limit import Limiter
from cache_gateway_guard import wrap
from cache_gateway_concurrency import Capacity
from cache_gateway_metrics import Metrics
from cache_backend_pool import Pool
def main():
    p=argparse.ArgumentParser()
    p.add_argument("--config",required=True)
    p.add_argument("--port",type=int,default=8080)
    args=p.parse_args()
    cfg=json.loads(Path(args.config).read_text())
    tokens=cfg["tokens"]
    models={t:frozenset(m) for t,m in cfg["models"].items()}
    if "backends" in cfg:
        upstream=Pool({name:(row["models"],adapter(row["origin"],Path(row["token_file"]).read_text().strip())) for name,row in cfg["backends"].items()})
    else:
        upstream=adapter(cfg["origin"],Path(cfg["upstream_token_file"]).read_text().strip())
    metrics=Metrics()
    guarded=wrap(upstream,Capacity(cfg.get("concurrency",32),cfg.get("tenant_concurrency",4)),metrics,lambda t,m:m in models.get(t,()))
    serve(tokens,guarded,Limiter(cfg.get("rate",10),cfg.get("burst",20)),args.port,metrics=metrics)
if __name__=="__main__":main()
