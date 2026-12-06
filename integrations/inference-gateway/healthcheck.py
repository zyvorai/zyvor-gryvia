"""Container-local liveness probe."""
import json,urllib.request
def main():
    with urllib.request.urlopen("http://127.0.0.1:8080/healthz",timeout=2) as response:
        if response.status!=200 or json.loads(response.read(4096)).get("status")!="alive":raise SystemExit(1)
if __name__=="__main__":main()
