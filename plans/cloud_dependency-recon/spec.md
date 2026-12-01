# Spec: cloud_dependency-recon

## Purpose

Produce an evidence-backed map of every network dependency of the BAOBAO stock software. Each entry states what the dependency is, which function it serves, whether it is alive, and how it could be replicated or bypassed. The map is the only accepted control input for `cloud/server-replica`. The analysis writes nothing to the device and leaks no secret.

## Requirements

### Requirement: Complete dependency inventory

The recon SHALL produce one `DependencyEntry` per distinct endpoint used by the stock app or the vendor helpers. Each entry SHALL carry its evidence references.

#### Scenario: Endpoint seen in a single source only

- **WHEN** an endpoint appears only in static analysis
- **THEN** its entry is `confidence: suspected` and names the missing source type

#### Scenario: Endpoint confirmed

- **WHEN** an endpoint appears in static evidence and in passive or dynamic evidence
- **THEN** its entry is `confidence: confirmed`

### Requirement: Function chain coverage

The report SHALL name the dependency behind each hop of boot → online → wake → ASR → NLU → TTS → playback. A hop with no dependency SHALL be marked `local` with its evidence.

#### Scenario: Voice query traced

- **WHEN** a voice-query scenario has been captured, passively or dynamically
- **THEN** the report shows the ordered endpoints contacted from wake to playback

### Requirement: Read-only and secret-safe

The recon SHALL perform no device write. It SHALL keep credential values only under `work/recon/secret/`.

#### Scenario: Secret in a report draft

- **WHEN** `build-map.sh` finds a value from `work/recon/secret/` in a tracked file or in the report
- **THEN** it exits with `RECON_SECRET_LEAK_GUARD`, and the file is not written

## Acceptance Checks

- [ ] `work/recon/dependency-map.json` validates against `DependencyEntry`.
- [ ] Every boot→playback hop has a confirmed entry, or is marked `local`, or names its missing evidence.
- [ ] Every entry has a liveness value with `probed_at`, or `not-run` with a reason.
- [ ] Every entry has `replicability`, `redirect_method` and `recommendation`.
- [ ] `git grep` finds no value from `work/recon/secret/` in tracked files.
- [ ] The user has accepted `docs/cloud-dependency-map.md`.
