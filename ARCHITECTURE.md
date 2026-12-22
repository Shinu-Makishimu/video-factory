# Execution model

The CLI reads one v4 document. Environment settings come from a separate trusted local file. A scenario cannot select an interpreter, an MCP endpoint or a shared output root.

| Package under `src/video_factory` | Responsibility |
|---|---|
| `cli`, `configuration` | Commands, diagnostics, JSON Schema and input migration |
| `planner`, `continuity` | Resolve assets, check timelines and state, compile ordered references and time-coded direction |
| `providers` | H3 limits and request translation, MCP submission and local worker processes |
| `generation`, `storage` | Lock, immutable run snapshot, fingerprints, atomic JSON receipts and recovery |
| `audio`, `postprocessing` | Speech and score requests, stage cache, effects, lip sync, mix, subtitles and encoding |
| `assembly`, `qa` | Single-scene boundary, master checks, decoded media analysis and review flags |

`schemas/` defines authoring and migration contracts. `configs/` supplies H3 defaults and a sample local environment. `examples/` contains asset-free scenarios. `tests/` and `scripts/` cover offline regression and tracked-file checks.

## Generation and recovery

Plan every scene before starting work. For an H3 scene, the provider protocol accepts a request and run folder and returns a local master. The concrete client stages byte-identical references by content hash under the shared output root. An optional image generation request precedes video. Live validation checks resolved inputs, seed, dimensions, steps and the window plan. A shared file lock serializes cooperating clients.

Each run owns `plan.json`, `status.json`, optional `image.json` and `video.json`, and `stages/`. Save a request ID before sending. A returned receipt can recover a single matching final gallery item within the shared root. A saved master must match its digest. An ambiguous submission stops for operator inspection. There is no background scheduler.

The finisher accepts an internal request object generated from `finish`. The older schemas support migration and internal compatibility. Authors need only v4. Cache keys include stage inputs, path content digests, FFmpeg version and the configured provider revision. Successful attempts publish a receipt by replacement. Failed attempts retain diagnostics. Resume verifies the current plan against the snapshot. Cache scope is one run and model revisions are operator supplied.

## Boundaries

Multi-scene plans record predecessor dependencies, retain original references and reject execution until assembly is implemented. No speculative frame is substituted. Native speech is prompt-driven. Timed external tracks can silence native audio during dialogue. QA separates stream errors from heuristic flags. Existing QA and SeedVR2 workers materialize arrays for a clip, so do not use them for long-form masters yet.
