"""Provider-only, advisory GPU operations API."""
import asyncio
import json
from fastapi import APIRouter, Depends, HTTPException, Request
import gpu_operations_planner as planner
import fleet_planner as fleet
from kubernetes.client import ApiClient
from .common import Deps, require_admin, run, http_error

OPERATIONS = {
    "fleet-risk": (fleet.risk, {"samples"}, {"horizon_seconds","thermal_limit_c","max_gap"}),
    "fleet-forecast": (fleet.forecast, {"samples","capacity"}, {"horizon_seconds","reserve","max_gap"}),
    "fleet-rebalance": (fleet.rebalance, {"nodes","workloads","now"}, {"checkpoint_max_age","reserve_per_node","max_sources"}),
    "inventory": (planner.inventory, {"nodes"}, set()),
    "doctor": (planner.doctor, {"sample"}, set()),
    "placement": (planner.placement, {"devices","memory_mib","milli_gpu"}, {"vendor"}),
    "route": (planner.route, {"workers","prefix_digest","tenant"}, set()),
    "energy": (planner.energy, {"samples"}, {"max_gap"}),
    "quote": (planner.quote, {"seconds","devices","hourly_rate"}, set()),
    "recovery": (planner.recovery, {"checkpoints","expected_digest"}, set()),
    "fabric": (planner.fabric, {"links"}, {"min_ratio"}),
    "simulate": (planner.simulate, {"devices","jobs"}, set()),
}

def build_router(deps: Deps):
    router = APIRouter(prefix="/api/gpu-operations", tags=["gpu-operations"],
                       dependencies=[Depends(deps.verify_auth), Depends(require_admin)])
    @router.get("/capabilities")
    async def capabilities():
        return {"mode":"advisory", "source":"caller-supplied", "operations":sorted(OPERATIONS), "observedEndpoints":["live-inventory","live-fleet"]}

    @router.get("/live-inventory")
    async def live_inventory():
        nodes = []
        cursor = None
        try:
            for _ in range(32):
                page = await run(deps.k8s_core.list_node, limit=250, _continue=cursor, _request_timeout=10)
                for node in page.items:
                    nodes.append({"metadata":{"name":node.metadata.name},
                                  "status":{"allocatable":node.status.allocatable or {}}})
                cursor = page.metadata._continue
                if not cursor:
                    return {"mode":"observed","source":"kubernetes","result":planner.inventory(nodes)}
            raise HTTPException(503,"Inventory exceeds pagination limit")
        except HTTPException:
            raise
        except Exception as exc:
            raise http_error(exc,"read accelerator inventory") from exc

    @router.get("/live-fleet")
    async def live_fleet():
        # Read every page or return an error, never silently report partial capacity.
        async def listing(method):
            items, cursor, seen = [], None, set()
            for _ in range(32):
                page = await run(method, limit=250, _continue=cursor, _request_timeout=10)
                # Serialize the generated models into Kubernetes JSON field names.
                with ApiClient() as serializer:
                    items.extend(serializer.sanitize_for_serialization(item) for item in page.items)
                cursor = page.metadata._continue
                if not cursor:
                    return items
                if cursor in seen:
                    break
                seen.add(cursor)
            raise HTTPException(503, "Fleet snapshot exceeds pagination limit")

        try:
            async def read_snapshot():
                nodes = await listing(deps.k8s_core.list_node)
                pods = await listing(deps.k8s_core.list_pod_for_all_namespaces)
                return nodes, pods

            nodes, pods = await asyncio.wait_for(read_snapshot(), timeout=30)
            result = fleet.live_fleet(nodes, pods)
            return {"mode":"observed", "source":"kubernetes", "result":result}
        except HTTPException:
            raise
        except asyncio.TimeoutError:
            raise HTTPException(503, "Fleet snapshot timed out")
        except (ValueError, TypeError, KeyError, AttributeError):
            raise HTTPException(503, "Incomplete or invalid fleet snapshot")
        except Exception as exc:
            raise http_error(exc, "read GPU fleet") from exc

    @router.post("/{operation}")
    async def analyze(operation: str, request: Request):
        if operation not in OPERATIONS:
            raise HTTPException(404, "Unknown operation")
        raw = bytearray()
        async for chunk in request.stream():
            if len(raw)+len(chunk)>131072:
                raise HTTPException(413,"Request too large")
            raw.extend(chunk)
        fn, required, optional = OPERATIONS[operation]
        try:
            body=json.loads(raw)
            if not isinstance(body,dict) or not required <= body.keys() <= required|optional:
                raise ValueError("invalid fields")
            if any(isinstance(v,list) and len(v)>256 for v in body.values()):
                raise ValueError("too many records")
            result=fn(**body)
            json.dumps(result,allow_nan=False)
        except (ValueError,TypeError,KeyError,AttributeError,ArithmeticError,IndexError,RecursionError):
            raise HTTPException(422,"Invalid operation input")
        return {"mode":"advisory","source":"caller-supplied","result":result}
    return router
