# Monitoring
The gateway metrics endpoint binds to loopback and is not routed by the public TLS proxy. Configure a trusted in-pod collector to scrape http://127.0.0.1:8080/metrics and forward metrics to Prometheus. Do not expose the endpoint through the client Service.
Import grafana-dashboard.json into Grafana with a Prometheus data source. Apply prometheus-rules.yaml only where Prometheus Operator is installed and configured to select the rule.
Metrics currently count guarded upstream requests, not every HTTP request. Mean duration is not a percentile. The alert requires sustained traffic above one request per second.
