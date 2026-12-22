# Verification record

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
