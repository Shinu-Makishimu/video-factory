# 7.5 development plan

For the proposed workflow across multiple runs, see [revision and take management](revision-workflow.md). The [semantic continuity plan](semantic-continuity/plan.md) covers shot evidence and measurement calibration.

## Operator guide

Use `video-factory audit-visual RUN_ID` for a read-only review of selected scene files. This command never starts WanGP. It rescans background and cut evidence and groups the stored frame findings. Retain the run, cache, QA receipts and original assets. Redirect stdout to a new file to keep an independent report. Check the source of a cut by comparing its incoming frame with the supplied opening image.

When both sides declare the same location without incoming state changes, compare the last and first thumbnails. Flag an advisory if mean channel difference exceeds the boundary threshold (default 26) or one of sixteen regions exceeds 2.5 times that threshold. Region indices run left to right from zero. An intentional composition change can also trigger this check. Do not use it to override a supplied opening image.

Use `video-factory render SCENARIO --fresh --continuity strict --retries 1` to bypass scene masters. Use `video-factory revisit RUN_ID` to rescan a matching plan under a new ID. It can rebuild missing cache entries. Add `--continuity strict --retries 1` for regeneration. Existing source inputs must match. Resume with `video-factory resume NEW_ID`. Strict mode opts into regeneration even for report-only scene QA. The limit is 0 to 3 extra samples per failing generated scene. Each sample changes the video seeds, including continuations. Downstream frame dependencies may regenerate.

Declared static shots with an environment asset are checked for a sustained palette shift affecting at least three corners for half a second. The default mean difference from the reference is over 36 and the shift from the shot anchor must exceed 75 percent of that threshold. The environment threshold can override 36. Camera and lighting intervals and explicit cuts reset the anchor. Subject occlusion can mislead this check. Similar palettes and incorrect initial frames can evade it. Reference warnings and same-location cut differences are advisory.

Inspect status.json, attempts and QA receipts. A failed extra sample is recorded with its errors in attempts and the original take is kept. A sample whose submission has no known outcome ends the retries for that scene, including on resume, until its receipt is reconciled with the provider. Strict failures return exit 2 and expose review_export in place of final. A completed run still requires human review. Report mode never regenerates due to findings. Default commands without these options keep their original behavior.

## Delivery sequence

The factory takes one v4 JSON document for a short shot, a multi-scene episode or a long performance. Keep the authored timeline, sound, camera direction and references intact. Keep operational budgets separate from creative direction.

1. Extend 7.3 observations with incident intervals, reference warnings and persistent environment checks. Respect directed motion, cuts and light changes. Compare adjacent shots sharing a declared location separately from the 7.4 cut protection rule.
2. Add a strict render policy with finite alternative seeds. Retain source receipts and compare candidates before assembly. Reuse unaffected masters when reviewing historical runs. A fresh run must bypass all scene master receipts. Keep technical completion separate from approval.
3. Verify with short synthetic clips, arbitrary frame rates, existing long-scene and master audio tests. Compare a prior episode against an independent fresh render and review the original, inputs and candidates through WanGP. Record false alarms and missed failures.
4. Next add explicit per-boundary composition tolerances, calibrated segmentation and subject scale checks, then speech and speaker consistency gates before automated promotion. Measure detection precision, missed incidents and GPU cost by duration. Extend recovery tests to interrupted multi-hour jobs and streaming reports.

Keep 7.1 frame and overlap accounting, 7.2 soundtrack sample checks and 7.4 preview isolation. Release requires human review of dialogue, identity and seams. A seed change can change native speech.

## Private offline review

Run `video-factory audit-visual RUN_ID --output-dir private/review-001` on a completed or blocked edit. Choose a new or empty directory outside the runs tree. Open `index.html` locally. Keep the entire directory private. It contains stills, paths, prompts, action text and receipt details. Omit the option for the original JSON audit.

Each shot represents one retained clip or a source-only scene. Read the outgoing and incoming times relative to the cut. Inspect the effective opening separately from provider frame zero and the selected edit. The edit may have dropped a shared frame or applied finishing. Beat times are scene-relative. The evidence file records the selected attempt, input order, roles, digests, sample indices, state changes and original incidents.

A planned-only asset cannot prove submission. Missing or inconsistent receipts leave gaps. The report uses scenario direction only when the file matches its recorded digest. Pixel differences are review aids. A cut, camera move or subject passing in front of the lens can produce large differences. Environment corner comparisons are low confidence. The legacy audit retains its older unfiltered warnings separately. Human review is required for pose, identity, motion and whether a picture satisfies the prompt. This command never submits or retries a job.
