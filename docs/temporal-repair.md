# Temporal repair and blind review

Run from the same factory environment as the completed production. Keep the run, its referenced scene cache, QA receipts and environment references available. No scenario edits or inference service are required to repair an existing run.

```powershell
video-factory repair RUN_ID
video-factory repair RUN_ID --policy preview --limit 8 --budget 1800
video-factory review-repair RUN_ID KEY
video-factory review-repair RUN_ID KEY --choose neither --note "Visible edge at the exit"
```

KEY is the first 16 characters of the preview result key. Play the randomized A and B clips at normal speed with sound before inspecting either boundary frame by frame. Choose A, B or neither. Record missed defects, unnecessary changes, edge stability, speech timing and whether the splice was identifiable. Select a replacement only after checking the entire affected interval. The review records the selected file and hash under reviews. The original run status, cached shots and exports stay intact.

For future work, add `--temporal report` or `--temporal preview` to render, resume or rerender. These commands retain their normal generation behavior before the repair step. Use repair when regeneration must be excluded. Existing authored scene rules run as before.

## What to inspect

Look under `runs/RUN_ID/temporal/7.4/KEY/`. The result file points to a unique attempt directory. The plan contains half-open frame ranges, protected boundaries, grouped evidence and reasons. Source coordinates refer to the finished clip before episode normalization. Repeated occurrences are mapped independently. The current factory normalizes from frame zero and trims the tail. Ambiguous resampling, padding and unverifiable offsets fail closed.

Report mode plans only. Preview mode processes at most the limit of eligible intervals in one atomic candidate. Each method gets one attempt per configuration. The budget is in seconds and is checked between work stages and during compositing and assembly. It cannot interrupt a running FFmpeg call. Identical completed attempts and failures are cached. A changed implementation or configuration starts a separate attempt from the saved baseline.

The compositor streams the assembled edit, replacing only recorded regions. The master uses lossless RGB and copies audio. Inspect masks, motion estimates, before and after QA, phase, decisions, comparisons and summary. A failed check keeps the baseline selected. Rejected files are diagnostics. A passing preview still requires review. No method is approved for unattended acceptance.

## Scope

- Static background loss requires an aligned clean environment reference, an abrupt sustained change to a separable screen, and a credible healthy anchor. The foreground matte and shadow estimate are recomputed per frame. The same plate supports long intervals. Transparent objects, reflections, fine contours and moving cameras need particular scrutiny.
- Isolated colour pulses, short damaged frames and small camera jolts require reliable neighbouring motion. Declared cuts, camera moves, lighting changes and possible flashes constrain edits. Extended reconstruction, arbitrary inpainting, subject invention and mouth synthesis are unavailable in this policy. Ripple is excluded.
- Lost tracks are checked from both sides when anchors exist. Detector failures alone never authorize reconstruction. Identity, lip sync and perceptual invisibility require human review. Thresholds are provisional. Automated QA compares timing, decoded audio, mask containment, motion, detail, episode flags and delivery compression. It cannot certify creative intent.
