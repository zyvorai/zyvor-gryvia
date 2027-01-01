// Copyright 2027 Zyvor AI Labs · https://zyvor.dev
// SPDX-License-Identifier: LicenseRef-Zyvor-Production-2.0

// The launch gallery: ready-made starting points for the job and workspace forms. A template only fills the
// form; admission, quota and cost estimate are the ones every submission goes through.
import { EMPTY_FORM, type JobFormValues } from './jobs'

type Template = {
  id: string
  title: string
  blurb: string
  /** What is in the form. */
  facts: string[]
  /** What the user has to change or check before it does useful work. */
  youProvide: string
}

export type JobTemplate = Template & { kind: 'job'; job: Partial<JobFormValues> }
export type WorkspaceTemplate = Template & { kind: 'workspace'; workspaceType: 'jupyter' | 'vscode' }
export type LaunchTemplate = JobTemplate | WorkspaceTemplate

const PYTORCH = EMPTY_FORM.image

export const TEMPLATES: LaunchTemplate[] = [
  {
    id: 'notebook',
    kind: 'workspace',
    workspaceType: 'jupyter',
    title: 'Jupyter notebook',
    blurb: 'An interactive notebook with a GPU and storage that survives pause and resume.',
    facts: ['Workspace', '1 GPU'],
    youProvide: 'A name. Check the GPU type, storage size and idle timeout.',
  },
  {
    id: 'vscode',
    kind: 'workspace',
    workspaceType: 'vscode',
    title: 'VS Code',
    blurb: 'code-server in the browser, next to a GPU.',
    facts: ['Workspace', '1 GPU'],
    youProvide: 'A name. Check the GPU type, storage size and idle timeout.',
  },
  {
    id: 'gpu-check',
    kind: 'job',
    title: 'GPU smoke test',
    blurb: 'Prints the name of the GPU the job landed on, then exits.',
    facts: ['Training job', '1 GPU', '15m timeout'],
    youProvide: 'A job name. The command runs as it is.',
    job: { command: "python -c 'import torch; print(torch.cuda.get_device_name(0))'", image: PYTORCH, timeout: '15m', cpu: 4, memory: '16Gi' },
  },
  {
    id: 'fine-tune',
    kind: 'job',
    title: 'Fine-tune a model',
    blurb: 'A single-GPU fine-tuning run with a time limit.',
    facts: ['Fine-tuning job', '1 GPU', '8h timeout'],
    youProvide: 'Your training script and data: replace train.py with a command your image contains.',
    job: { type: 'fine-tuning', command: 'python train.py', image: PYTORCH, timeout: '8h', cpu: 8, memory: '64Gi' },
  },
  {
    id: 'distributed-training',
    kind: 'job',
    title: 'Multi-node training',
    blurb: 'PyTorch torchrun across 2 nodes with 8 GPUs each.',
    facts: ['Training job', '2 × 8 GPUs', '24h timeout'],
    youProvide: 'Your training script: put it in the image and replace train.py. Lower the node and GPU counts to fit your cluster.',
    job: {
      // $(VAR) is expanded by Kubernetes from the variables the operator sets on distributed jobs.
      command:
        'torchrun --nnodes=$(NNODES) --node_rank=$(NODE_RANK) --nproc_per_node=$(NPROC_PER_NODE) --master_addr=$(MASTER_ADDR) --master_port=$(MASTER_PORT) train.py',
      image: PYTORCH,
      distributedEnabled: true,
      nodes: 2,
      gpusPerNode: 8,
      timeout: '24h',
      cpu: 32,
      memory: '256Gi',
    },
  },
  {
    id: 'inference-server',
    kind: 'job',
    title: 'Inference server (vLLM)',
    blurb: 'An OpenAI-compatible server on port 8000. It runs until you delete it.',
    facts: ['Inference job', '1 GPU', 'no timeout'],
    youProvide: 'The model, if not the small default. The pod downloads it from Hugging Face, so it needs network access.',
    job: {
      type: 'inference',
      command: 'python3 -m vllm.entrypoints.openai.api_server --model Qwen/Qwen2.5-0.5B-Instruct --port 8000',
      image: 'vllm/vllm-openai:v0.6.3',
      cpu: 8,
      memory: '32Gi',
    },
  },
]

export function templatePath(t: LaunchTemplate): string {
  return t.kind === 'job' ? `/jobs/new?template=${t.id}` : `/workspaces?template=${t.id}`
}

export function jobTemplate(id: string | null): JobTemplate | undefined {
  return TEMPLATES.find((t): t is JobTemplate => t.kind === 'job' && t.id === id)
}

export function workspaceTemplate(id: string | null): WorkspaceTemplate | undefined {
  return TEMPLATES.find((t): t is WorkspaceTemplate => t.kind === 'workspace' && t.id === id)
}
