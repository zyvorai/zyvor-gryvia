#!/usr/bin/env python3
"""Run physical CUDA correctness and bandwidth probes inside an allocated GPU pod."""
import argparse
import json
import time
import math

def main():
    p = argparse.ArgumentParser()
    p.add_argument("--seconds", type=int, default=10)
    p.add_argument("--min-gpus", type=int, default=1)
    args = p.parse_args()
    if not 1 <= args.seconds <= 600 or not 1 <= args.min_gpus <= 64:
        p.error("seconds must be 1..600 and min-gpus 1..64")
    import torch
    if not torch.cuda.is_available() or torch.cuda.device_count() < args.min_gpus:
        raise RuntimeError("Physical CUDA allocation unavailable")
    results = []
    for i in range(torch.cuda.device_count()):
        d = torch.device("cuda", i)
        props = torch.cuda.get_device_properties(d)
        a = torch.ones((1024, 1024), device=d)
        b = torch.ones_like(a)
        c = a @ b
        torch.cuda.synchronize(d)
        if not torch.allclose(c, torch.full_like(c, 1024)):
            raise RuntimeError("CUDA matmul correctness failure")
        start = time.monotonic()
        n = 0
        while time.monotonic() - start < args.seconds:
            c = a @ b
            torch.cuda.synchronize(d)
            n += 1
        elapsed = time.monotonic() - start
        if not bool(torch.isfinite(c).all()):
            raise RuntimeError("Nonfinite GPU output")
        # Exercise a bounded VRAM allocation and exact readback.
        buf = torch.arange(1024 * 1024, dtype=torch.int32, device=d)
        if not torch.equal(buf.cpu(), torch.arange(buf.numel(), dtype=torch.int32)):
            raise RuntimeError("VRAM readback mismatch")
        results.append(dict(index=i, name=props.name, total_memory=props.total_memory,
                            capability=list(torch.cuda.get_device_capability(d)),
                            matmul_gflops=2 * 1024**3 * n / elapsed / 1e9,
                            iterations=n, elapsed_seconds=elapsed))
    print(json.dumps(dict(schema="gryvia.cuda-probe/v1", cuda=torch.version.cuda,
                          torch=torch.__version__, devices=results), allow_nan=False), flush=True)

if __name__ == "__main__":
    main()
