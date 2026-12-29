# Execution model

The [proposed revision workflow](docs/revision-workflow.md) describes how to preserve authorship and take selection across runs. The execution model below describes current behavior.

The [7.5 continuity workflow](docs/continuity-gate.md) wraps scene finishing and 7.3 inspection before assembly. An optional policy and fresh master variants persist in the run plan. Candidate selection precedes any dependent continuation. Same-location cut warnings remain independent of temporal repair. Historical audits read scene receipts without starting providers.

The CLI accepts direction files through `direct` and v4 scenarios through the planner. Environment settings come from a separate trusted local file. A scenario cannot select an interpreter, an MCP endpoint or a shared output root.

| Package under `src/video_factory` | Responsibility |
|---|---|
| `cli`, `configuration` | Commands, diagnostics, JSON Schema and input migration |
| `writer`, `writer_story`, `writer_shots` | Ask a local model for story logic and individual framings. Python times beats, tracks presence and props, and runs the director's lint after each shot. |
| `director` | Load a direction (`document`), check its shots (`shots`), cast voices, draw and verify the storyboard, compile v4 (`compiler`) and deliver the film (`produce`) |
| `planner`, `continuity` | Resolve assets, check timelines and state, compile ordered references and time-coded direction |
| `providers` | H3 limits and request translation, MCP submission and local worker processes |
| `generation`, `storage` | Lock, immutable run snapshot, fingerprints, atomic JSON receipts and recovery |
| `audio`, `postprocessing` | Speech and score requests, stage cache, effects, lip sync, mix, subtitles and encoding |
| `assembly`, `qa` | Clip and episode assembly, master checks, decoded media analysis and review flags |

`ui` is a separate Rust program that serves the studio window on the local computer. It never imports the package. It runs the same commands as a user would, one at a time, and reads their reports: `jobs` is the queue, `project` keeps drafts and old versions, `doc` edits a direction, `view` writes the pages.

`schemas/` defines authoring and migration contracts. `configs/` supplies H3 defaults and a sample local environment. `examples/` contains asset-free scenarios. `tests/` and `scripts/` cover offline regression and tracked-file checks.

## Direction

The `director` package sits above v4. It reads a [direction file](docs/direction.md), threads prop states through all shots and stops on any contradiction before inference. Each camera setup gets one empty set picture. Shot keyframes are edits of that picture, and pixels the edit did not need to change return to the original. A local vision model answers the authored questions about each keyframe and later about each finished shot. The compiled scenario goes through the same planner, provider and cache as a handwritten one.

## Generation and recovery

Plan every scene before starting work. For an H3 scene, the provider protocol accepts a request and run folder and returns a local master. The concrete client stages byte-identical references by content hash under the shared output root. An optional image generation request precedes video. Live validation checks resolved inputs, seed, dimensions, steps and the window plan. A shared file lock serializes cooperating clients.

Each run owns `plan.json`, `status.json`, optional `image.json` and `video.json`, and `stages/`. Save a request ID before sending. A returned receipt can recover a single matching final gallery item within the shared root. A saved master must match its digest. An ambiguous submission stops for operator inspection. There is no background scheduler.

The finisher accepts an internal request object generated from `finish`. The older schemas support migration and internal compatibility. Authors can write direction files or v4 scenarios. Cache keys include stage inputs, path content digests, FFmpeg version and the configured provider revision. Successful attempts publish a receipt by replacement. Failed attempts retain diagnostics. Resume verifies the current plan against the snapshot. The episode cache under the configured runs directory shares scene masters, finishing stages, boundary images and normalized cuts. Keys incorporate provider revision, scene settings, referenced file digests and any selected regeneration variant. Run-level manifests and status files point to those shared artifacts. Keep the cache with the runs. Model revisions are operator supplied.

## Boundaries

Each episode rounds cumulative scene endpoints to frames. Master intervals use absolute sample offsets, including the exact decoded final sample. H3 padding and repeated boundary frames are removed before finishing. A scene may reuse the final frame of its predecessor. The coordinator serializes GPU work under the factory lock.

Each cut is normalized separately. FFmpeg reads the ordered cuts through a concat list, copies video and encodes the continuous soundtrack once. QA scans decoded frames and audio in batches. The master checksum compares decoded 24-bit PCM. Mouth motion and identity require separate review. Keep SeedVR2 jobs short because its worker still materializes a clip in memory.

## 7.3 data flow

1. The planner resolves bible defaults, scene deltas and action transitions. Only authored values enter expected state. Canonical image paths and hashes accompany every H3 request. A boundary supplies image_start. It never writes to image_refs. Ordered explicit references precede sorted cast, location and sorted prop references. Each entry retains the author's asset order.
2. The existing finisher and optional singing stage produce the source for scene QA. The tracked mouth path streams square crops to InfiniteTalk, verifies context and restores only the feathered mouth mask. A rejected attempt saves a warning and a byte copy of the input.
3. providers/vision runs CPU template matching or a local preprocessing worker under the factory lock. A stage index maps frame numbers to masks, boxes and scores or shot-normalized depth. Cache hits verify referenced PNGs. Frame buffers stay bounded. Metadata, raw depth scratch files and reports grow with duration.
4. qa/visual compares frames and tracks, including continuation joins. Explicit hard cuts, directed lighting and camera intervals reset applicable comparisons. Ordinary scene cuts have no inter-scene comparison. A previous_frame dependency compares its predecessor unless an explicit state delta starts the scene.
5. postprocessing/repair evaluates each permitted attempt once. The selected clip must preserve decoded frame count, frame timestamps, dimensions, rate, audio presence, decoded PCM, offset and drift. Reject new technical flags, worsened findings, lost coverage, unavailable analysis, severe detail loss or leakage outside the interval. A strict measured improvement is required. This gate cannot establish artistic quality. The source finisher manifest stays immutable. The run status records candidate paths, reports, reasons and final selection. Assembly uses the selected clip, so dependent continuations may invalidate while independent H3 scenes stay cached.

The optional CPU stage shifts channels by smoothed regional statistics. It never averages image pixels across time. Matte smoothing occurs in crop coordinates and cannot extend beyond the current support. Motion tracking is translational. Camera rotation, pose, occlusion and true landmark correspondence remain review items.
