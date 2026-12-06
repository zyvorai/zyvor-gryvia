"""Inspect optional runtime installations without importing GPU engines."""
from importlib.metadata import version,PackageNotFoundError
def discover():
    out={}
    for name in ("vllm","sglang","tensorrt-llm","torch","kubernetes","ucx-py"):
        try:installed=version(name)
        except PackageNotFoundError:installed=None
        out[name]={"version":installed,"installed":installed is not None,"native_connector_verified":False}
    return out
if __name__=="__main__":
    import json
    print(json.dumps(discover(),indent=2))
