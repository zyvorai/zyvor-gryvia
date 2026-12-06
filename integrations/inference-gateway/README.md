# Gryvia inference gateway
Build from the repository root:
```sh
docker build -f integrations/inference-gateway/Dockerfile -t gryvia-gateway:local .
```
Copy config.example.json into a private configuration directory as gateway.json. Replace the example credential with a cryptographically random token and configure a trusted HTTPS backend. Place its credential in upstream-token. Ensure UID 65532 can read the mounted files.
The server binds to loopback only. Run a trusted TLS reverse proxy in the same network namespace; do not publish the unauthenticated metrics endpoint externally. Route only /v1/chat/completions to clients. /healthz is a liveness check, not backend readiness.
For local container testing:
```sh
docker run --rm --read-only --cap-drop ALL --security-opt no-new-privileges -v "$PWD/private-config:/config:ro" gryvia-gateway:local
```
The gateway currently supports non-streaming requests only. Limits and circuit state are process-local. The image and runtime require validation before production use.
