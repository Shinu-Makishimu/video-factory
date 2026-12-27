# Verification

Future acceptance criteria are listed in the [revision and take management plan](revision-workflow.md). The results on this page apply only to the checks and versions identified below.

The continuity gate tests cover synthetic 12, 24 and 60 fps intervals, directed camera and lighting changes, prop transitions, regional discontinuities, fresh generation, read-only audit, selective retry, rejection and resume. These tests cannot verify generated dialogue, composition or identity.

## Level 7.2 local verification

The suite passed all 35 baseline cases and seven new cases. Synthetic 60-second MP3 and 600-second WAV projects produced 1,440 and 14,400 frames respectively at 24 FPS. Tests check packet timestamps, decoded soundtrack equality, fractional boundaries at 44.1 kHz, selective regeneration, interrupted execution, continuation, mouth isolation and a generated B-roll opening. GPU providers are mocked in the suite.

A separate RTX 4090 test used an H3 guitar shot and an external song excerpt. WanGP rejected a 107-frame window and accepted 124. InfiniteTalk Single ran with GUV at 25 FPS on a 384-pixel square face crop. The initial memory profile exhausted GPU memory. Profile 5 completed two windows. The worker chose the unique 133-frame output over an 81-frame preview. The final 1024 by 576 MP4 contained 124 frames at 24 FPS, zero measured stream offset and drift, and an identical decoded 24-bit PCM checksum to the guide interval. The lossless composite changed no samples outside the mouth rectangle. A cached resume reproduced the MP4 checksum without inference.

The mouth moves in the reviewed frames. Syllable matching, expressive quality, sustained head position and full-project visual continuity remain unverified. The full music video was planned only.

## Baseline audit

The prior repository had a reconstructed generation baseline, a later checkpoint and a finishing implementation. Its older incomplete report predates the later tested implementation. The clean source tree was checkpointed separately, tagged and archived with its Git history. Private runtime folders were copied outside this repository. The original 50 tests passed.

The previous director depended on a frozen external JSON hash, an adjacent engine checkout, an injected import path and a shared workflow directory. Workers assumed fixed interpreter, model and font paths. Historical scheduled queues, semantic inspection, segmented workflows and their outputs remain in the preserved workspace. They are outside this package. The existing inference installation also contained a local MultiTalk modification, so reproducing older lip tests on a clean installation requires separate verification.

## Evidence by layer

| Scope | Observed | Open question |
|---|---|---|
| H3 profile | Saved continuous requests at 481 frames, 24 FPS, eight steps, native sound, speech and mouth movement directed together | Perceived synchronization, exact words, pronunciation and speaker consistency |
| Private fixtures | Ten documents migrated and planned, including Metro, fashion, hairstyle, multilingual monologue and animated dialogue | No new GPU jobs |
| Request parity | Four temporal prompts and settings matched saved receipts after resolving historical staged paths and runtime overrides. The live Metro validation accepted one window at seed 3301 | New submission, queue recovery and Qwen opening still need live runs |
| Finishing | Source checkout and isolated wheel exported an existing native Metro master. Video measured 1024 by 576, 481 frames at 24 FPS, audio offset zero and end difference about minus 0.67 ms. Source SHA-256 stayed unchanged | Signal analysis flagged a possible cut from 0.875 to 0.917 seconds. Artistic and listening review remain open |
| Alternative workers | Prior tests exercised speech, InfiniteTalk, ACE-Step, MMAudio and SeedVR2. The package retains adapters | New worker paths and weight compatibility need live verification |
| Offline regression | Synthetic FFmpeg and mock tests cover configuration, migration, recovery, cache, QA and single-clip export | No long-form assembly or hosted CI result |

The raw native master and a historical silent export are distinct artifacts. Use the raw master for audio-preservation tests. QA warnings remain advisory. A completed status records technical completion only.

## Level 7.3 verification, 2026-12-25

The pre-upgrade checkpoint d887d32 includes all seven prior tracked modifications. Its recovery bundle passed git bundle verify. Baseline pytest passed 60 tests and 13 subtests.

| Layer | Evidence | Scope limit |
|---|---|---|
| Offline | 75 tests and 13 subtests, Ruff lint and formatting, schema checks, tracked tree audit | Local Windows environment |
| Planning | Seven private fixtures covering three Two Bears stories, Metro, 40-second try-on, 23-scene music video and 17-scene Sir Bazhan. Canonical plan JSON hashes matched the 7.2 checkpoint for all seven | Planning only |
| CPU | A 50-frame alternating grey clip fell from 28.0 to 8.29 on mean reversing channel change. Five protected frames were excluded from editing. Tests cover source retention, timing, PCM, moving masks and duplicate and lost targets | Synthetic, no perceptual claim |
| Mock providers | H3 cache reuse across policy edits, both tracked InfiniteTalk routes, Ripple guide, offset and trim, MatAnyone-style mask sequence and raw depth normalization | No live inference for these paths |
| Real GPU | RTX 4090, installed SAM 3.1, one local image, score 0.827957, box [117,98,277,656]. Repeated lookup reused the mask receipt | No temporal or landmark accuracy claim |
| Unavailable | No local MatAnyone weights, Depth Anything V2 Large weights or Ripple LoRA found. No model downloads or installation edits | Live compatibility and offset calibration remain open |
| Artistic | No production footage approved or rated | Review faces, lip placement, motion, colour and backgrounds on actual shots |

### Reproduce the offline checks

From a configured project checkout in PowerShell run

```powershell
.venv/Scripts/python.exe -m pytest -q
.venv/Scripts/ruff.exe check .
.venv/Scripts/ruff.exe format --check .
.venv/Scripts/python.exe scripts/audit_tree.py
git diff --check
.venv/Scripts/python.exe -m video_factory validate examples/stabilize.json
.venv/Scripts/python.exe -m video_factory plan examples/stabilize.json
```

The last two commands need examples/input.mp4 as described in the README. To reproduce the synthetic flicker fixture in an empty example folder use

```powershell
ffmpeg -n -v error -f lavfi -i "nullsrc=s=160x96:r=25:d=2,geq=lum='80+24*mod(N,2)':cb=128:cr=128" -c:v libx264 examples/input.mp4
.venv/Scripts/python.exe -m video_factory render examples/stabilize.json
```

Private regression files and machine-specific inference logs are intentionally absent from the source archive.
