# Semantic continuity implementation plan

Extend the [existing continuity gate](../continuity-gate.md). Derive checks from declared intent, reference roles and observed motion. Keep project names, fixed timestamps and scenario-specific thresholds out of production code and shared tests. Use actual frame rates, dimensions and durations within provider limits. Preserve v4 defaults and isolate provider bindings behind adapters.

**Current baseline.** The working tree includes a private shot-by-shot export through `audit-visual RUN_ID --output-dir DIRECTORY`. See the [operator guide](../continuity-gate.md) for usage and limits. Verify evidence coverage before adding a local visual reviewer or expanding retry policy. The [revision workflow](../revision-workflow.md) describes how this evidence will support take selection and boundary checks.

## Ideas from Crisalida Studio

Design references from Crisalida Studio at commit 1227ffc. The first milestone requires no plugin or model installation.

- Calliope separates the use of a reference from the file itself. Its canvas describes numbered references and continuation, its check is separate from rewriting, and takes retain prompt versions. See skill/crisalida-studio/references/script.txt (canvas, card wire, check, take show), web/script/assets/cliCommands-lpwSxeC_.js and the reference-numbering logic in index-BJm_g22y.js. Borrow the representation and read-only check. A prompt check alone cannot verify pixels or physical motion.
- Iris offers useful measurement techniques in grade/masks.py finish_depth, grade/mattes.py, grade/standin.py and web/grade/js/match.js. The factory already has masks, tracking and shot-level depth normalization. Test robust percentiles and temporal smoothing against the current min/max baseline. Compare background lightness quantiles and shadow/midtone/highlight casts in OKLab. Use comparable regions and reject insufficient coverage. Never compare independently normalized depth values as absolute distances across shots. Avoid automatic grading.
- Morpho's web/refine/js/compare.js synchronizes time, zoom and frame stepping. Borrow this for reviewing two takes of the same shot. For adjacent shots use a cut-centred strip with signed times and distinct labels for outgoing, reference and incoming frames. Do not treat different shot times as synchronized takes.
- Keep the existing factory CLI, cache, local WanGP provider, locks and audio handling. Skip the hosted UI, remote assistants, new model downloads and a second project store. These are design ideas. No Crisalida code or assets were copied. Retain the MIT notice if source is reused later.

## Delivery order and acceptance checks

The [revision workflow](../revision-workflow.md) assigns each milestone to a level. A belongs to 7.5. The deterministic checks in B ship with 7.7 and its state fields and visual questions with 8.0. Review records from C are part of the 7.6 revision record, and retry by cause ships with 8.1. D ships with 8.0. The letters describe scope, not a separate schedule.

**A. Offline replay and input accounting (implemented baseline, coverage review pending).** The optional export writes a local HTML index, stills and machine-readable evidence outside the runs tree. The default CLI retains JSON output. Check each row for scene and clip IDs, time range, source action, intended opening and ending, camera, lighting, actual ordered references with role and asset digest, start strategy, selected take, prompt digest and origin of every value. Show the actual image independently of its description. Mark missing evidence explicitly.

1. Resolve inputs from plan, selected attempt, master and provider receipts. Resolve cached generated openings by exact job association and digest where available. Show unavailable or ambiguous for missing evidence. Never silently substitute frame zero. For old snapshots use a verified matching scenario for roles, then a checked compiled binding, otherwise unknown. Do not infer roles from filenames. Keep the existing changed-input refusal.
2. At every seam present the last second, effective opening and incoming first second, then add beat samples. Compare outgoing to intended incoming, intended incoming to actual start image, image to rendered frame zero and frame zero to later movement separately. Label the earliest supported cause and allow multiple issues. Keep authored cuts and include location changes. Apply exceptions per field only.
3. Route character references to identity and appearance. Route environmental references to set and lighting. Treat composition, camera, continuity start and motion guidance as distinct uses. Allow a file to play multiple explicit roles. Only compare suitable full-frame views for environment similarity. Do not hide low-confidence evidence.
4. Require one entry per shot and one comparison per adjacent pair. Account for every opening and reference, including unavailable evidence. Preserve original incidents. Verify zero provider calls with a failing mock and unchanged run and cache hashes.

**B. Check the resolved request before video submission.** Reuse continuity/__init__.py prompt and providers/h3.py compile_clips. Derive prompt labels and request order from one binding list per clip. Test supplied, generated, reference-only, previous-frame and multipart modes, including the Picture 1 offset on later clips. A continuation uses the last retained frame, never padded tail frames. Keep provider-native audio rules. Do not automatically continue every cut.

- Check role conflicts, missing bindings, contradictions in explicit state and unaccounted transitions at planning time. Store intended and observed values separately. No silent edits to supplied images, prompts or durations.
- Inspect the resolved image after generation/render_unit selects the previous frame or providers/wangp.py generate obtains the generated opening image, immediately before video submission. Use the same check for supplied images. For reference-only requests skip the image check explicitly. Preserve idempotent resume for jobs already submitted. A cached master needs retrospective review without forced generation.
- For visual questions use a local model or operator to record observable facts first, then compare with intent. Require image IDs and evidence for each result. Use match, conflict, unknown and intentional change. Deterministic binding errors can stop invalid requests. Visual uncertainty remains advisory. Test a front-facing image paired with rear-view intent, an allowed reverse shot and a different prop changing while subject position jumps.

Add optional state fields for place, lighting, time passage, movement region, facing, relative scale, entrances, exits, camera and intentional changes. Separate world position from screen position. A change to one property must leave unrelated checks active.

**C. Review and retry by cause.** Extend existing generation.guarded attempt records with an immutable link to the resolved request, opening hash, observations, operator decision and reason. Store reviews in the revision record, separate from media receipts, under a key derived from evidence hashes and check version. A changed reviewer must not invalidate video masters. A changed actual input must invalidate affected dependencies. Compare at matched frames and inspect both neighboring seams before acceptance. Fixed input conflicts return to the author. Motion errors with a valid opening may use bounded video retries under explicit policy. Stop on repeated failures and preserve the original.

**D. Calibrate measurements.** Add synthetic moving masks, one-frame offsets, occlusion, intentional camera motion and depth outliers. Benchmark shot-level percentile normalization, masked background motion, colour drift and subject ratios independently. Require correct direction and timing, no smoothing across cuts and no extrapolated masks. Keep optional GPU work behind the existing lock. Run unrelated held-out scenes before any semantic blocking. Split metrics by planning, input and render failures.

Estimate camera translation and zoom from background features. Test subject ordering, landmark crossings and scale when pose and depth permit. Combine vehicle orientation, displacement and size trend. Treat a missing track as uncertainty.

## Validation and release

- Add synthetic tests in tests/test_continuity_gate.py for a prop change plus an unrelated jump, explicit time passage, a legal reverse shot, a deliberate reversing vehicle, occlusion, perspective scaling, locked vs following camera, and mismatched anchors. Keep private names and images out of tests.
- Measure cause accuracy separately from timestamp overlap, plus false alerts per minute, unknowns, runtime and GPU cost. Validate across unrelated held-out scenarios. Keep private benchmark targets outside the shared implementation.
- Require unchanged frame and sample counts, no retries for fixed-input conflicts and no blocking false positives on intentional controls. Preserve human review and the original take.

Review A against the acceptance checks before expanding B through D. No new renderer, model training, automatic scenario rewriting, public fixtures from private runs or regeneration in A.
