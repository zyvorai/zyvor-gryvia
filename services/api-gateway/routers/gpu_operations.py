"""Provider-only, advisory GPU operations API."""
import json
from fastapi import APIRouter, Depends, HTTPException, Request
import gpu_operations_planner as planner
from .common import Deps, require_admin

OPERATIONS = {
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
        return {"mode":"advisory", "source":"caller-supplied", "operations":sorted(OPERATIONS)}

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
