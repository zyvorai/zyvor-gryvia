# Copyright 2027 Zyvor AI Labs · https://zyvor.dev
# SPDX-License-Identifier: LicenseRef-Zyvor-Production-2.0

"""Cooperative same-world DDP recovery example using fenced_checkpoint.

A trusted supervisor must begin each attempt and supply its generation/ID to
every rank. A restart with stale credentials fails; no rank can self-elect.
Run on CPU/gloo or NVIDIA GPU/NCCL using torchrun with --max_restarts=0.
"""
from datetime import timedelta
import io
import os

import torch
import torch.distributed as dist
from torch.nn.parallel import DistributedDataParallel as DDP

from fenced_checkpoint import CheckpointStore, FenceError
from elastic_train import BATCH, batch


def main():
    generation = int(os.environ["GRYVIA_FENCED_GENERATION"])
    attempt = os.environ["GRYVIA_FENCED_ATTEMPT"]
    store = CheckpointStore(os.environ["GRYVIA_FENCED_ROOT"], os.environ["GRYVIA_FENCED_STORE_ID"],
                            os.environ["GRYVIA_JOB_UID"], os.environ["GRYVIA_MODEL_DIGEST"],
                            os.environ["GRYVIA_DATASET_DIGEST"])
    total = int(os.environ.get("TOTAL_STEPS", "80"))
    every = int(os.environ.get("CHECKPOINT_EVERY", "5"))
    use_gpu = os.environ.get("GRYVIA_TRAIN_DEVICE", "cpu") == "cuda"
    if total < 1 or every < 1:
        raise ValueError("invalid training step configuration")
    local_rank = int(os.environ.get("LOCAL_RANK", "0"))
    device = torch.device("cuda", local_rank) if use_gpu else torch.device("cpu")
    if use_gpu:
        torch.cuda.set_device(device)
    dist.init_process_group("nccl" if use_gpu else "gloo", timeout=timedelta(seconds=120))
    try:
        rank, world = dist.get_rank(), dist.get_world_size()
        state = store.status()
        if (state["generation"], state["attempt"], state["worldSize"]) != (generation, attempt, world):
            raise FenceError("supervisor has not authorized this exact group")
        if world > BATCH:
            raise ValueError("example requires world size no greater than batch")
        torch.manual_seed(0)
        model = DDP(torch.nn.Linear(4, 1, bias=False).to(device),
                    device_ids=[local_rank] if use_gpu else None)
        opt = torch.optim.Adam(model.parameters(), lr=0.05)
        restored = store.restore(generation, attempt, rank)
        start = 0
        if restored is not None:
            payload, start = restored
            saved = torch.load(io.BytesIO(payload), map_location=device, weights_only=True)
            if saved["step"] != start:
                raise ValueError("checkpoint payload step mismatch")
            model.module.load_state_dict(saved["model"])
            opt.load_state_dict(saved["optimizer"])
        print("rank %d generation %d restored step %d" % (rank, generation, start), flush=True)
        for step in range(start+1, total+1):
            x, y = (v.to(device) for v in batch(step))
            xs, ys = x.tensor_split(world)[rank], y.tensor_split(world)[rank]
            opt.zero_grad()
            (torch.nn.functional.mse_loss(model(xs), ys, reduction="sum") * world / BATCH).backward()
            opt.step()
            if step % every == 0 or step == total:
                blob = io.BytesIO()
                torch.save({"step": step, "model": model.module.state_dict(),
                            "optimizer": opt.state_dict()}, blob)
                ref = store.save_global(generation, attempt, step, rank, blob.getvalue())
                if rank == 0:
                    print("committed", ref, flush=True)
        dist.barrier()
    finally:
        dist.destroy_process_group()


if __name__ == "__main__":
    main()
