# Observability: baoserver_architecture

## Events

| Event Kind | Wave | Fields | Purpose |
| ---------- | ---- | ------ | ------- |
| `arch.wave.completed` | W0..W6 | `wave`, `files_before`, `files_after`, `loc_before`, `loc_after`, `tests_passed` | Track measured brownfield delta per wave |
| `arch.cycle.broken` | W4..W5 | `cycle_name`, `extracted_module` | Confirm `db <-> migrations` and `http_server <-> web_app` cycles eliminated |
| `arch.upward_edges.cleared` | W1..W3 | `layer`, `edges_removed`, `port_module` | Confirm 17 upward cross-layer imports reduced to 0 |
| `arch.delta.published` | W6 | `repo`, `plan`, `gdrive_path`, `files_gt_800_after` | Confirm delta ledger uploaded to `gdrive:products/cmsai/metrics/` |

## Metrics

- `baoserver_arch_files_gt_800_loc`: Baseline `11` -> Target `0`.
- `baoserver_arch_import_cycles`: Baseline `2` -> Target `0`.
- `baoserver_arch_upward_imports`: Baseline `17` -> Target `0`.
- `baoserver_arch_test_pass_count`: Baseline `193/194` (1 timing flake) -> Target `194+/194+` (`100%`).
