# Carbon-aware & cost-aware placement — design sketch

**Priority 5** from [NEXT-FEATURES.md](../docs/NEXT-FEATURES.md).

## Goal

Let the existing node scorer prefer nodes that are currently lower-carbon or lower-cost, without changing the core placement algorithm. Recommend-only first.

## Minimal viable shape

1. **Signal**
   - Optional node annotation or label `gryvia.io/carbon-intensity` (gCO2eq/kWh) and `gryvia.io/electricity-price` (currency per kWh).
   - Can be written by an external controller or the GPU operator from a regional feed.

2. **Scoring (opt-in)**
   - New annotation on the job: `gryvia.io/carbon-aware=true`.
   - When set, `scoreNodes` adds a bonus for lower carbon intensity (and optionally lower price).
   - Nodes without the signal are neither rewarded nor penalised.

3. **Status**
   - Placement explanation can include `preferredForCarbon: true` on the chosen node.
   - No hard filtering — this is a preference only.

## Non-goals

- Real-time carbon API integration in the first slice.
- Automatic preemption based on carbon.
- Changing billing rates based on carbon.

## Next concrete steps

- [ ] Add the scoring bonus behind the annotation.
- [ ] Unit test with synthetic node labels.
- [ ] Document the labels and the annotation.
