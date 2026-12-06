"""Loopback gateway entrypoint; terminate TLS at a trusted reverse proxy."""
import argparse,json
from pathlib import Path
from cache_gateway_http import serve
from cache_gateway_upstream import adapter
from cache_rate_limit import Limiter
from cache_gateway_guard import wrap
from cache_gateway_concurrency import Capacity
from cache_gateway_metrics import Metrics
def main():
    p=argparse.ArgumentParser()
    p.add_argument("--config",required=True)
    p.add_argument("--port",type=int,default=8080)
    args=p.parse_args()
    cfg=json.loads(Path(args.config).read_text())
    tokens=cfg["tokens"]
    models={t:frozenset(m) for t,m in cfg["models"].items()}
    upstream=adapter(cfg["origin"],Path(cfg["upstream_token_file"]).read_text().strip())
    guarded=wrap(upstream,Capacity(cfg.get("concurrency",32),cfg.get("tenant_concurrency",4)),Metrics(),lambda t,m:m in models.get(t,()))
    serve(tokens,guarded,Limiter(cfg.get("rate",10),cfg.get("burst",20)),args.port)
if __name__=="__main__":main()
