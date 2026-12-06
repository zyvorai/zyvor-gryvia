# Private Kubernetes staging
Build and publish the image to a trusted registry and replace the local image reference before applying deployment.yaml.
Create the configuration secret from private files:
```sh
kubectl create secret generic gryvia-gateway-config --from-file=gateway.json --from-file=upstream-token
kubectl apply -f integrations/inference-gateway/deployment.yaml -f integrations/inference-gateway/networkpolicy.yaml -f integrations/inference-gateway/pdb.yaml
```
The gateway listens only on loopback. No Service is intentionally provided until a trusted TLS proxy sidecar is configured. The ingress policy denies all incoming pod traffic. Egress is not restricted by this manifest; configure backend-specific egress rules for your environment.
The optional HPA requires metrics-server. Limits are per replica, not distributed. Liveness is not inference readiness. These manifests are staging scaffolding and have not been validated against a live cluster.
