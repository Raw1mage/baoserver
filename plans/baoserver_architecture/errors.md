# Errors: baoserver_architecture

## Outcome Codomain

| Module | Value | Class | Means | Emitted at |
| ------ | ----- | ----- | ----- | ---------- |
| `module_contract.gate` | `0 blockers` | ok | All modules mapped, ceilings met, 0 cycles, 0 upward imports | `plan-validate.ts --placeholders block` |
| `module_contract.gate` | `MODULE_CONTRACT_ACTIVITY_UNMAPPED` / `CEILING_EXCEEDED` | failed | Unmapped file, facade >500 LOC, or leaf >1000 LOC without split waiver | `plan-validate.ts` |
| `module_contract.gate` | `MODULE_ABOVE_TARGET` | empty | Leaf 801..1000 LOC warning (no blocker, targeted for split) | `plan-validate.ts` |
| `module_contract.gate` | `DID NOT RUN` | not-run | `.state.json.module_contract` absent | `plan-validate.ts` |
| `module_contract.gate` | `n/a (deterministic AST/LOC)` | indeterminate | Static file & AST checks are deterministic | `n/a (deterministic AST/LOC)` |
| `import_graph.audit` | `cycles=0, upward=0` | ok | Strict acyclic DAG across `A1..A6` | `Wave 6 import audit` |
| `import_graph.audit` | `SCC>1 or upward>0` | failed | Cycle or upward import remains | `Wave 6 import audit` |
| `import_graph.audit` | `n/a (94+ modules always scanned)` | empty | Full package scan always non-empty | `n/a (94+ modules always scanned)` |
| `import_graph.audit` | `not-run` | not-run | Skipped before Wave 1 | `Wave 0` |
| `import_graph.audit` | `n/a (static AST graph)` | indeterminate | Tarjan SCC is deterministic | `n/a (static AST graph)` |

## Error Catalogue

| Code | Condition | Surface | Recovery |
| ---- | --------- | ------- | -------- |
| `MODULE_SOURCE_UNMAPPED` | Existing `.js`/`.ts` file under `baoserver/` missing from `idef0.json` | `plan-validate.ts` blocker | Add module entry to owning leaf activity in `idef0.json` |
| `FACADE_CEILING_EXCEEDED` | Facade file > 500 LOC without `split:` waiver | `plan-validate.ts` blocker | Extract logic into leaf modules or add `split: <path>` during transition |
| `MONOLITH_CEILING_EXCEEDED` | Leaf file > 1000 LOC without `split:` waiver | `plan-validate.ts` blocker | Split into `<= 800` LOC leaves per `idef0.json` |
| `CODE_MAP_DRIFT` | `README.en.md` `## Code map` out of sync with `idef0.json` | `plan-validate.ts` | Run `plan-sync.ts` (never hand-edit README) |
| `IMPORT_CYCLE_DETECTED` | `SCC > 1` in `baoserver.*` import graph | Wave gate check | Extract shared contracts into lower layer (`db_schema.py`, `ports.py`) |
| `UPWARD_IMPORT_DETECTED` | Lower layer imports higher layer (`A1->A3`, `A2->A4/A5`, `A4->A2/A5`) | Wave gate check | Invert via `core/media_models.py` or `edge/ports.py` Protocol injection |
