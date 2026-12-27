# Revision and take management, 7.6 to 8.1

**Proposal, 2026-12-27.** The level numbers describe delivery order. They are not release claims. The baseline below reflects 7.5 as merged. See the [roadmap](../ROADMAP.md), [execution model](../ARCHITECTURE.md) and [verification record](verification.md).

## Goal

Revise a finished episode without losing an approved performance. An editor should be able to keep one take's picture, use a reviewed line from another take, regenerate a dependent shot and inspect both joins before accepting a new edit. The same workflow must work for a single shot, an episode and a performance with a continuous soundtrack. The first release, 7.6 and 7.7, accepts a donor line only as a separate audio file prepared by the editor. Assisted line repair arrives in 7.8.

Keep creative direction in the scenario. Keep selected media, protected ranges, decisions and retry budgets in a separate revision record. A revision must be reproducible without project-specific Python, overwriting a parent run or embedding private production data in shared tests.

## What works today

| Area | Current implementation | Gap |
| --- | --- | --- |
| Planning and reuse | [Planner](../src/video_factory/planner/__init__.py) compiles v4. [Generation](../src/video_factory/generation/__init__.py) keys episode masters by request, continuations, references, expected state when present, versions, overrides and variant. | Cache reuse does not record editorial approval. A changed scenario requires a new plan. |
| Recovery | Resume checks the existing plan. Rerender varies one scene's cache identity. [Revisit](continuity-gate.md) creates a new run from matching inputs and may regenerate missing material. | A new variant can repeat a fixed seed. None of these commands compares two scenario revisions and selects components across runs. |
| Finishing | A source scene can use `finish.source`. Bound dialogue supports `replacement_file`. [Mixing](../src/video_factory/postprocessing/media.py) mutes native audio across the replacement interval with margins. | A mixed track includes ambience. Replacing a line can remove effects. Source scenes cannot carry the original H3 direction in the same scene definition. |
| Review | [Visual audit](continuity-gate.md) can export offline evidence. [Strict review](../src/video_factory/qa/continuity.py) can retry sustained environment loss on eligible static scenes with an environment reference. | A technical cut flag or same-location warning alone does not trigger that retry. A completed run still needs editorial review. |
| Dialogue | [Speech audit](../src/video_factory/qa/speech.py) compares recognized words against the script. | It skips scenes without actions, rejects master soundtracks and cannot verify the speaker or lip motion. A fully source-based edit has no eligible scenes. |
| Repair | [Temporal previews](temporal-repair.md) support isolated review. | Selecting a donor line, marking foot contacts and choosing a cut-in still require editorial decisions. |

Use the [semantic continuity plan](semantic-continuity/plan.md) for request evidence and visual measurements. Maintain one evidence format across these efforts. Its milestones are delivered inside the levels below and are not a second schedule.

| Milestone | Delivered with | Boundary |
| --- | --- | --- |
| A. Offline replay | 7.5 baseline. Finish the coverage review before 7.6 | Supplies the evidence that revision records link to |
| B. Resolved request check, deterministic part | 7.7, before provider execution is enabled | Bindings, roles, request order and the effective opening. Errors block submission |
| B. State fields and visual questions | 8.0 | Declared intent and image content. Advisory until calibrated |
| C. Review records | 7.6 | Use the decision fields of the revision record. Do not add a second review store |
| C. Retry by cause and candidate comparison | 8.1 | Extends the bounded retries from 7.5 |
| D. Calibration | 8.0, before any semantic check can block | Held-out material and separate metrics |

## 7.6 — Revision records and take selection

Build 7.6 and 7.7 together. Start with a read-only comparison and an offline assembly using existing files. Add provider execution after the plan and recovery tests pass.

1. Read a parent run and a new scenario. Validate both independently. Match stable scene and action IDs. Report additions, removals, reorderings and ambiguous matches. Require explicit mapping for renamed or split actions. Never match by array position alone.
2. Inventory the selected edit, original masters, retained clip ranges, effective openings, provider receipts and available alternatives. Verify SHA-256 before reuse. Record unavailable evidence explicitly. A hash proves byte identity, not approval.
3. Store a versioned revision record outside the source scenario. Record parent run IDs, scenario digests, timing basis, tool versions, selected take per component, donor intervals, transforms, locks, reasons and review decisions. Identify each take by run, scene, attempt and media digest. Keep original paths private and resolve them against authorized roots.
4. Allow independent selection of picture, native mix, isolated dialogue, effects and soundtrack only when those assets exist. Label mixed audio as mixed. See the audio sources below. Preserve the original script and link each output range back to its action even when rendering from a source file.
5. Write new artifacts and decisions atomically. Recheck hashes before execution and before promotion. Resume only unfinished work. A missing locked asset blocks that selection and names the missing evidence. Never silently substitute another take.

The [CLI guide](revisions.md) covers these commands, additional parents, ID mappings and provider opt-in. Planning is read-only. Execution is a separate operation.

```text
video-factory revise PARENT_RUN UPDATED_SCENARIO --dry-run
video-factory revise PARENT_RUN UPDATED_SCENARIO --output REVISION_FILE
video-factory takes REVISION_FILE [--scene SCENE_ID]
video-factory select REVISION_FILE --scene SCENE_ID --component COMPONENT --take TAKE_ID --reason TEXT
video-factory select REVISION_FILE --scene SCENE_ID --component dialogue --action ACTION_ID --file AUDIO_FILE --reason TEXT
video-factory lock REVISION_FILE --scene SCENE_ID --component COMPONENT [--range START END] --reason TEXT
video-factory unlock REVISION_FILE --scene SCENE_ID --component COMPONENT --reason TEXT
video-factory approve REVISION_FILE --scene SCENE_ID --note TEXT
video-factory apply-revision REVISION_FILE
```

- `takes` lists each candidate with its run, attempt, media digest, available components, known findings and existing decisions. It reads files only.
- `select`, `lock`, `unlock` and `approve` append a decision with time, reason and the digests it applies to. They never render. Earlier decisions remain in the record.
- Selection, lock and approval are separate states. Selecting a take does not approve it. Changing a selected digest or a neighboring join makes an approval stale. Changing a locked component requires `unlock` first.
- `apply-revision` refuses unresolved ID mappings, stale digests and conflicting locks. It may assemble unapproved selections, but marks that export as needing review.
- Define `schemas/revision.v1.schema.json` before the commands. Validate every write against it. Hand edits are allowed only when the file still validates.

**Audio sources.** The pipeline does not separate speech from ambience. An H3 native track is always a mix, even when the shot contains one speaker.

| Source | Treated as | Limit in 7.6 and 7.7 |
| --- | --- | --- |
| Native audio of a take | Mixed | Select the whole native mix for the scene. Do not offer it as isolated dialogue |
| `replacement_file` or another separate recording | Isolated dialogue, when the editor declares it | Must fit the authored slot. Existing mixing mutes native ambience for the slot plus 30 ms on each side |
| Section cut from a donor's native mix | Mixed donor line, prepared by the editor outside the factory | Carries donor ambience. Record the donor take and interval, and require listening at both edges |
| Finish effects, music and master soundtrack files | Separate assets | Keep the existing rule against combining a master soundtrack with other audio |

Automatic extraction and ambience repair belong to 7.8. Source separation needs a model that is not installed. Treat it as a separate decision, not a dependency of this plan.

The dry run should list each affected range, previous selection, reason, proposed work, uncertain dependencies, required reviews and upper bound on provider calls including retries. Distinguish opening-image calls from video calls. Do not start a server or submit work to estimate the plan.

**Acceptance.** Assemble a synthetic edit from two parent runs with zero inference calls. Verify selected source digests, unchanged parents and traceability back to the authored lines. Interrupt after selection and after export. Resume without duplicate work. Reject a modified donor and ambiguous IDs. Run the full edit through the commands without editing the revision file by hand. Refuse to change a locked component, and mark an approval stale after its take changes. Refuse a native mix offered as isolated dialogue.

## 7.7 — Dependency planning and protected boundaries

Separate creative dependencies, artifact inputs and editorial locks. A lock constrains selection. It does not prove that neighboring shots join correctly.

| Change | Minimum work | Check before accepting |
| --- | --- | --- |
| Review threshold or reviewer version | Recompute affected observations | Master identity unchanged |
| Isolated dialogue or effect | Remix affected intervals and rebuild affected exports | Picture and unaffected PCM preserved where no re-encoding is required |
| Prompt, seed, reference or model input | Rebuild affected generation and dependent finishes | Resolve effective opening and retained tail |
| Scene ID renamed with an explicit mapping | Reuse the mapped master by digest and refresh references to the ID | Zero provider calls, even though the current cache key changes |
| Declared state (`expected`) with an unchanged compiled request | Recompute state and boundary observations | Master digest unchanged. If the prompt also changed, apply the row above |
| Scenario file moved or copied | Reuse masters. Reuse finishes when their actual inputs match | No provider calls |
| Previous-frame continuation | Compare the actual boundary image used by the child | Regenerate a dependent unlocked child only if its effective inputs changed |
| Shared location or character | Recheck affected shots and their neighbors | Regenerate only for changed generation inputs or an explicit retry |
| Duration, trim or order | Recompute frame offsets, audio samples, beat positions and joins | Check every shifted range and master soundtrack interval |
| New predecessor before locked footage | Preserve locked picture and flag the join | Review both sides or approve an explicit edit |

**Current cache keys.** `render_unit` in [generation](../src/video_factory/generation/__init__.py) builds the master key from the scene ID, request, continuations, `expected`, reference digests, tool versions, overrides and variant. The finish key includes the scenario path and scene ID. A rename or a state edit therefore misses the cache today and regenerates the scene, whatever the revision record says.

- Resolve a selected or mapped master through the revision record by digest before computing a cache key. A key miss must never regenerate a selected take.
- Remove the scene ID, `expected` and scenario path from the new media fingerprint. Keep them in the QA and edit fingerprints. Changes that reach the compiled prompt still change the media fingerprint.
- Read old masters through their existing `master.json` receipt and verify the digest. Index them under the new fingerprint without moving, rewriting or deleting the old entry. When the inputs cannot be reconstructed, keep the master selectable by digest and do not reuse it automatically.
- Retain cache files referenced by a selection or lock. Any future cleanup must check revision records first.

Use separate fingerprints for generated media, finished picture, audio, assembly and QA. Include any audio that actually drives a lip performance in the picture dependencies. Cache the decoded retained boundary independently of container bytes. Preserve frame rate, pixel format and crop metadata. Never use padded frames as continuation inputs.

Evaluate in dependency order. Mark downstream work conditional until the predecessor is selected. Stop propagation at the first unchanged effective boundary unless another input changed. Reject cycles, impossible durations and conflicting locks before submission. Compare the final second before a join, the effective opening and the first retained second after it, clamped to available footage. Protect intended cuts and reverse angles.

**Acceptance.** Rename a scene, edit only its declared state and copy the scenario, each with zero provider calls. Reuse a master created before the fingerprint split. Cover a chain, an independent branch, a locked child, a multipart scene and fractional audio boundaries. An audio-only edit with identical picture causes zero video calls. A changed tail invalidates only reachable consumers. A changed reviewer causes zero provider calls. Verify both neighboring seams after a substitution.

## 7.8 — Speech review and repair

Extend the [dialogue workflow](dialogue-and-environment.md) with two independent evidence sources. Voice activity detection locates speech-like intervals. Recognition supplies words and confidence. Compare both with action slots on the selected edit and again on the assembled timeline. A correct transcript can coexist with additional unintelligible speech.

- Preserve expected speaker, language, delivery mode, line text, timing, pauses and allowed background speech. Support visible, offscreen and internal speech. Require mouth evidence only when applicable.
- Report missing, repeated, truncated and out-of-slot speech separately. Treat overlapping voices, masked faces and unavailable models as unknown. Verify voice identity only with suitable authorized reference material.
- Preview repairs in ascending scope. Consider an aligned donor line, an isolated replacement, a reviewed mix or a new performance. Check lead-in, room tone, tails, peaks and boundary clicks. Never silently stretch a line beyond its slot or overwrite the continuous soundtrack.
- Keep word comparison, active speaker, lip movement and perceived quality as separate findings. Preserve the original mix for comparison.

**Acceptance.** Include extra speech missed by recognition, a silent listener, an offscreen speaker, a clipped final word, a donor longer than the slot and a source-only edit with a revision record. Report unavailable checks without passing them. Verify adjacent audio and unchanged picture.

## 7.9 — Event timing and local edits

Start with manual markers. Store an event ID, actor or object, source frame, time base, target sample, tolerance, confidence and provenance. Translate through retained ranges into episode time exactly once. Round at the output sample boundary. Use the project rate, never a fixed frame rate or sample rate.

Match ordered audio transients to contacts within a bounded window. Flag missing and extra events. Preview isolated shifts with short fades and preserved ambience. Keep overlapping dialogue protected. Report measured peak error relative to the marker separately from uncertainty in the visual annotation. Automatic contact detection is a later experiment.

For a visible jump between otherwise approved takes, allow an explicit cut-in or alternate angle with a protected time range, framing and donor recorded in the edit. Check resolution, headroom, continuity and both seams. Do not introduce a cut automatically to hide an unresolved defect.

**Acceptance.** Test irregular footsteps, a door closing, simultaneous impacts, silence and a deliberate sound delay. Verify no duplicate transients, unchanged total samples and frames, and bounded error for unambiguous markers. Require review when a clean sound cannot be isolated.

## 8.0 — Intent and semantic review

This level delivers the visual part of milestone B and milestone D. The deterministic request checks already run since 7.7. Validate declared intent before inference. Check incompatible camera instructions, missing state transitions, impossible event order, inconsistent speaker visibility and insufficient time for required actions. Distinguish a camera orbit from an actor turning in world space. Support deliberate time passage, reverse shots, occlusion and changes in lighting.

After rendering, compare observations with the same declared intent. Classify each issue as a direction conflict, request mismatch, generation defect, edit defect or insufficient evidence. Return direction conflicts to the author. Do not retry an unchanged contradictory request. Optional local model assessments must retain model version, evidence range and confidence. Keep them advisory until calibrated on unrelated material.

**Acceptance.** Pair every violation with an intentional control. Measure false alarms per minute, missed events, cause accuracy, unknown coverage, runtime and GPU cost. Set release thresholds before evaluating held-out material.

## 8.1 — Candidate comparison and promotion

This level delivers retry by cause from milestone C. Compare against the selected baseline at matched times. Reject candidates that violate locks, timing, required evidence, protected audio or approved boundaries. Show improvements and regressions separately for picture, speech, motion and each join. Never use one aggregate score to hide a lost line or a damaged scene.

Keep the original when the result is inconclusive. Require human approval for conflicting evidence. Bound attempts and GPU work, stop on repeated identical inputs or no progress, and reconcile uncertain provider submissions before retrying. Store the decision and allow rollback by selecting the previous revision.

**Acceptance.** Reject a visually improved take with worse speech, a repaired shot with a broken outgoing join and a candidate with missing required evidence. Demonstrate rollback without regeneration.

## Verification and rollout

1. Run synthetic offline tests with mocked providers and call counters. Extend the existing episode, recovery, long-scene, replacement, speech, temporal and continuity suites. Keep v4 defaults and existing CLI behavior unchanged.
2. Run a private comparison against an approved edit. Reproduce its selection, donor audio, marked effects and intentional cuts using only the revision record and assets. Verify hashes for reused inputs, decoded frames or PCM for lossless ranges and timing plus perceptual review for re-encoded ranges.
3. Exercise a second unrelated project with different frame rate, scene order and soundtrack policy. Record planned versus actual provider calls, cache hits, retry reasons and review decisions. Separate technical completion from creative approval.
4. Publish only synthetic fixtures and aggregate verification results after review. Keep runs, full prompts, private scenarios, media, transcripts, local paths and review exports out of shared documentation and version control.

The first release target is a repeatable 7.6–7.7 edit using existing masters and explicit decisions. Speech analysis, contact detection and semantic scoring can evolve independently. See [verification](verification.md) for existing evidence and its limits.
