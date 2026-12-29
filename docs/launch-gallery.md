# Launch gallery and Connect panel

## Launch gallery

**Work, then Launch gallery** (`/gallery`) in the dashboard lists ready-made workloads. Picking one opens the normal
submit form (or the new-workspace dialog) with the values filled in, so the cost estimate, quota and budget
headroom and the admission check are the same as for any submission. Nothing is created until you submit.

| Template | Creates | Before you submit |
| --- | --- | --- |
| Jupyter notebook, VS Code | a [workspace](workspaces.md) with 1 GPU | name it; check GPU type and storage |
| GPU smoke test | a job that prints its GPU name | name it |
| Fine-tune a model | a fine-tuning job, 8 h timeout | replace `python train.py` with a command your image contains |
| Multi-node training | a `torchrun` job, 2 nodes x 8 GPUs, 24 h timeout | provide the script; fit the counts to your cluster |
| Inference server (vLLM) | an inference job serving on port 8000 | change the model if needed; the pod needs network access to download it |

Job templates start from the H100 type, or from a type your nodes report if there is no H100. To serve a model from the
registry with autoscaling, use the Inference page instead.

The templates live in `web-ui/src/lib/gallery.ts`; they are part of the dashboard build, not cluster objects.

**Status:** covered by component tests. The template images and commands have not been run on GPUs.

## Connect panel

A job with a running pod has a **Connect** card on its page; a running or idle workspace has a **Connect** button on
its card. Both list commands to copy:

- jobs: `gryvia logs`, `gryvia status`, `kubectl exec` and `kubectl port-forward`;
- workspaces: `gryvia workspace open` (with the [workspace proxy](workspaces.md) on), `gryvia workspace ssh` and
  `sync`, `kubectl logs` and `kubectl port-forward`.

The `kubectl`-based commands (including `workspace ssh` and `sync`) use your own kubeconfig and need permission to
exec or port-forward in the namespace. The panel adds no new way into the cluster: there is no SSH daemon or tunnel.
With the proxy on, no port-forward is offered for a notebook's or editor's main page, because Jupyter then expects a
token users are not given.
