# Confidential GPU types

After changing `gryviaaijob_types.go` or `gryviagpunode_types.go` run:

```bash
make generate
make manifests
```

This regenerates `zz_generated.deepcopy.go` and the CRD YAMLs under `config/crd/bases`.

The admission hook is already wired; CRD regeneration is the remaining mechanical step before the feature can be applied to a cluster.
