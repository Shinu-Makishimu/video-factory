# Level 7.4 proposal — Automatic temporal repair across Video Factory

## Goal

Give the AI video factory a reusable way to detect, diagnose and repair defects in existing footage. A viewer should see continuous motion through the repaired interval and be unable to spot where the correction starts or ends. Preserve the original performance, edit, sound and timing. Never regenerate an entire scene or episode to repair a defect.

## Scope and constraints

- Implement the capability in the shared QA, planning, postprocessing and assembly pipeline. Support both completed runs and future renders.
- Use existing footage, QA evidence, optional references and declared creative intent. Derive timing, dimensions, subject IDs and shot boundaries from each run. No hardcoded character names, timestamps, scene IDs, prompts or project paths.
- Keep authored scenarios unchanged. A user can enable automatic repair through a run policy without writing frame ranges or repair rules. Preserve report-only operation and existing explicit rules.
- Keep originals and accepted baselines immutable. Generate only missing local content when reconstruction from existing frames is insufficient. Never fall back to whole-shot generation.
- Treat findings as evidence. A missed detection alone cannot establish that a subject vanished. Preserve intentional cuts, camera moves, lighting changes, occlusions and exits.

## Implementation steps

### 1. Connect QA to a reusable repair planner

Read the saved plan, scene reports, episode report and source media fingerprints. Map episode timestamps back to source frames using the actual edit timeline, including trims and repeated clips. Use half-open frame ranges throughout. Reject stale reports and ambiguous mappings.

Group connected findings by shot, affected region, subject and time. Diagnose overlapping symptoms together. Separate confirmed defects from detector failures and intended actions. Reacquire a lost track from both directions before authorizing pixel changes. Route uncertain cases to review.

**Deliverable** — A dry-run repair plan with evidence, confidence, source and output ranges, protected regions, candidate methods, attempt limits and reasons for skipped findings. Dry runs submit no generation jobs.

### 2. Build motion and appearance context

Find reliable frames before and after each defect within the same shot. Start with 0.5–1 second of context on each side, scaled to the source frame rate and motion. Estimate camera movement separately from subject movement. Use bidirectional optical flow, track confidence and occlusion masks to locate reliable pixels.

Separate read-only context, editable transition handles and the damaged core. Track silhouettes, foreground occluders, shadows and reflections. At shot edges, require credible one-sided evidence or send the interval to review. Never borrow motion across an intentional cut.

**Deliverable** — Frame-aligned masks, motion estimates, reference frames and a bounded edit region for each candidate.

### 3. Choose the least invasive viable correction

| Confirmed problem | First approach | Escalation |
|---|---|---|
| Exposure jump, colour drift or flicker | Fit a smooth correction from nearby aligned frames | Restrict to affected regions if lighting varies spatially |
| Camera jolt | Correct residual jitter while retaining intended motion | Reject excessive crop or missing borders |
| Isolated damaged frames | Interpolate using motion from both directions | Inpaint only unrecoverable pixels |
| Background corruption or duplicate object | Reproject clean background with foreground masks | Local temporal inpainting |
| Missing or deformed subject | Reacquire identity and reconstruct from reliable neighbours | Reference-guided masked repair |
| Mouth movement defect | Check landmarks against unchanged audio and adjacent poses | Local mouth correction only with reliable alignment |

For long defects, use overlapping windows with shared motion and identity references. Verify the joins between windows. Stop when there is insufficient evidence to preserve the performance. Avoid inventing an extended action from two distant frames.

Reuse existing colour stabilization and timeline checks. Keep Ripple optional until the installed weights, calibration, edit reference and frame offset are verified. Its current full-frame replacement must pass through the compositor before acceptance. Missing backends must produce an explicit review reason.

### 4. Integrate the repair seamlessly

1. Align corrected pixels to the original motion, pose and camera trajectory for each frame.
2. Match local exposure, colour, texture, sharpness, grain and motion blur against healthy neighbours.
3. Warp masks with the subject, respect depth and occlusion, and feather spatial edges. Preserve unaffected original pixels.
4. Ramp the correction in and out over adaptive handles, initially 0.25–0.5 seconds where suitable. Align motion before blending. Never crossfade two displaced silhouettes or blend a known defect back into view.
5. Check position, velocity and apparent acceleration at both joins. Reject ghosting, frozen motion, sliding edges, sudden sharpness changes and visible seams.

**Deliverable** — A separate lossless candidate on the original frame clock with original audio and a record of every editable pixel region.

### 5. Verify, retry or roll back

Extend the existing repair acceptance checks. Compare each candidate with its source and nearby healthy motion. Run QA on the repaired region, both handles and surrounding untouched frames.

- Require identical frame count, presentation timestamps, frame rate, resolution and duration. Verify decoded audio identity and unchanged A/V offset and drift.
- Require exact decoded pixel equality outside approved regions in the lossless working master. Check the delivery encode separately for compression or synchronization regressions.
- Require the targeted defect to improve without new defects. Check continuity of motion, appearance, identity and lip timing where applicable. Reject candidates if required checks are unavailable.
- Calibrate thresholds against clean sequences and human-labelled defects across multiple projects. A lower warning count alone cannot establish a successful repair.
- Bound retries by attempt count and compute budget. Start each independent attempt from the last accepted baseline. Retain the original on failure and record the reason as NEEDS_REVIEW.

### 6. Reassemble and report

Reuse cached unchanged media. Reassemble affected edits from accepted candidates, preserve the existing soundtrack and rerun episode QA, including every affected join. Roll back regressions. Prevent repeated processing of identical failed candidates by keying attempts on source, interval, method, parameters and model version.

Write a versioned output directory containing the plan, before/after QA, decisions, candidate files, masks, logs, comparison clips with surrounding context and repaired export. Report attempted, accepted, rejected, skipped and unresolved defects separately. Support resume without repeating completed work.

### 7. Validate generality before enabling unattended repairs

1. Create deterministic fixtures with known corruption and pristine originals. Include moving subjects, occlusions, panning, flashes, cuts, speech, shot edges, long gaps and multiple frame rates.
2. Test clean footage and intentional changes as negative controls. Verify no edits, no provider submissions and no false repair of intended actions.
3. Run offline tests for frame mapping, mask containment, seam detection, audio preservation, stale evidence, retries, rollback and cache reuse.
4. Benchmark on diverse existing projects. Use R7 only as one regression fixture. Keep an unrelated project out of tuning and evaluate it with the same policy and no scenario edits.
5. Compare original and repaired clips in blind playback at normal speed, then inspect both boundaries frame by frame. Record missed defects, unnecessary edits, visible seams, reviewer decisions and compute cost by method.

## Release criteria

- A completed run can be repaired without rewriting its scenario or submitting a full-scene or episode generation job.
- The same implementation handles unrelated projects without project-specific branches or manually authored repair intervals.
- Accepted repairs pass timing, audio, containment and continuity checks. Reviewers confirm the defect is resolved and cannot identify a visible splice in validation clips.
- Uncertain repairs remain reviewable with the original intact. Every decision is reproducible from saved evidence.
- Enable unattended acceptance only for repair methods that pass validation. Keep unvalidated methods in preview mode.
