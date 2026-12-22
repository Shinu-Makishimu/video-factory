# Execution model

The CLI reads one v4 document. Environment settings come from a separate trusted local file. A scenario cannot select an interpreter, an MCP endpoint or a shared output root.

| Package under `src/video_factory` | Responsibility |
|---|---|
| `cli`, `configuration` | Commands, diagnostics, JSON Schema and input migration |
| `planner`, `continuity` | Resolve assets, check timelines and state, compile ordered references and time-coded direction |
| `providers` | H3 limits and request translation, MCP submission and local worker processes |
| `generation`, `storage` | Lock, immutable run snapshot, fingerprints, atomic JSON receipts and recovery |
| `audio`, `postprocessing` | Speech and score requests, stage cache, effects, lip sync, mix, subtitles and encoding |
| `assembly`, `qa` | Clip and episode assembly, master checks, decoded media analysis and review flags |

`schemas/` defines authoring and migration contracts. `configs/` supplies H3 defaults and a sample local environment. `examples/` contains asset-free scenarios. `tests/` and `scripts/` cover offline regression and tracked-file checks.

## Generation and recovery

Plan every scene before starting work. For an H3 scene, the provider protocol accepts a request and run folder and returns a local master. The concrete client stages byte-identical references by content hash under the shared output root. An optional image generation request precedes video. Live validation checks resolved inputs, seed, dimensions, steps and the window plan. A shared file lock serializes cooperating clients.

Each run owns `plan.json`, `status.json`, optional `image.json` and `video.json`, and `stages/`. Save a request ID before sending. A returned receipt can recover a single matching final gallery item within the shared root. A saved master must match its digest. An ambiguous submission stops for operator inspection. There is no background scheduler.

The finisher accepts an internal request object generated from `finish`. The older schemas support migration and internal compatibility. Authors need only v4. Cache keys include stage inputs, path content digests, FFmpeg version and the configured provider revision. Successful attempts publish a receipt by replacement. Failed attempts retain diagnostics. Resume verifies the current plan against the snapshot. The episode cache under the configured runs directory shares scene masters, finishing stages, boundary images and normalized cuts. Keys incorporate provider revision, scene settings, referenced file digests and any selected regeneration variant. Run-level manifests and status files point to those shared artifacts. Keep the cache with the runs. Model revisions are operator supplied.

## Boundaries

Each episode rounds cumulative scene endpoints to frames. Master intervals use absolute sample offsets, including the exact decoded final sample. H3 padding and repeated boundary frames are removed before finishing. A scene may reuse the final frame of its predecessor. The coordinator serializes GPU work under the factory lock.

Each cut is normalized separately. FFmpeg reads the ordered cuts through a concat list, copies video and encodes the continuous soundtrack once. QA scans decoded frames and audio in batches. The master checksum compares decoded 24-bit PCM. Mouth motion and identity require separate review. Keep SeedVR2 jobs short because its worker still materializes a clip in memory.
