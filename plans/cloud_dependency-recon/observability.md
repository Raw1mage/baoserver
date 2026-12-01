# Observability: cloud_dependency-recon

## Events

- `recon.static.done`, `recon.passive.session`, `recon.dynamic.scenario`, `recon.map.built`, `recon.report.accepted` — each recorded in the event log (`.specbase/events.sqlite`) with a scope of this plan.

## Metrics

- Dependencies found, split into confirmed and suspected.
- Core-function coverage: hops of the boot→playback chain with a confirmed entry, out of the total.
- Liveness split: alive, dead, changed, not-run.
- Replicability split: easy, medium, hard, infeasible.
