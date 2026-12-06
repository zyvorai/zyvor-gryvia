# DRA claim module

Requires a Kubernetes cluster serving resource.k8s.io/v1, an existing namespace,
a compatible DRA driver and DeviceClass, and a configured Kubernetes provider.
The provider must have discovery and ResourceClaim lifecycle permissions.
The module does not install drivers or guarantee allocation.

```hcl
module "gpu" {
  source = "./integrations/terraform/dra-claim"
  namespace = "gpu-lab"
  name = "training-gpu"
  device_class = "gpu.nvidia.com"
  gpu_count = 2
}
```

A consuming Pod must reference the claim through spec.resourceClaims and
container resources.claims. Allocation can be deferred until scheduling.
Stop consuming workloads before destroying the claim. Do not use this module
to manage claims already owned by another controller or Terraform state.

Run terraform fmt -check, terraform init and terraform validate before use.
Plan and apply against an isolated test cluster first. No live validation has
been performed for this change.
