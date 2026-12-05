# GPU cloud runtime and commerce foundations

Internal Python modules sharing the existing SQLite capacity ledger. Run python -m unittest discover -v from services/capacity.

- Market publishes operator-owned capacity offers and atomically purchases a reservation at the advertised floor price, respecting quotas, physical capacity, time windows and bid ceiling. Awards and normal reservations share the same ledger. Quote lists offers, not guaranteed inventory. Closing an offer prevents new sales, not existing awards. These are fixed-price offers, not an auction, live cloud spot API or preemption engine.
- runtime renders digest-pinned, restricted Kubernetes Jobs for an operator-selected node and GPU resource, and computes conservative memory admission with explicit headroom. It never applies a Job, configures a driver, verifies node identity or isolation, or binds a reservation. Operators must validate images, namespace ownership, hostname labels, observed device-plugin resources and workload state, and submit through existing authenticated admission. Do not give tenants direct access to the renderer.
- revenue computes observed utilization and profit in integer units from trusted totals; no forecasting or payment settlement.

Existing Gryvia gateway, federation and inference operators remain authoritative for their respective production functions. This is not a second production control plane. No CUDA remoting, hardware VRAM overcommit, FluxVM/Kairon guest device attachment, Apple Metal remoting, live provider marketplace, white-label storefront or production scheduler integration is claimed. Those require explicit backend protocols, hardware access and end-to-end validation.
