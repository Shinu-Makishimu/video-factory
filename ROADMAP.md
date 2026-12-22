# Roadmap

## 7.0 ? Foundation in local alpha

Portable package, v4 authoring, migration, single-scene execution, provider preflight, immutable finishing, recovery, examples and offline tests are implemented. Remaining gates include fresh H3 and optional worker runs, QA review, Linux CI execution and licensing. See [verification](docs/verification.md).

## 7.1 ? Long-form production

Implement and test each step independently. Keep the current single-scene path operational.

1. **Timeline compiler.** Use rational time, integer video frames and audio samples. Define rounding and transition overlap once. Split long scenes at authored beats into provider-valid requests with explicit handles and trim ranges. Reject impossible allocations before submission. Test short, mixed and 600-second timelines including a final partial window.
2. **Persistent queue.** Store units, dependencies, attempts, provider IDs and output hashes in SQLite transactions. Lease one GPU unit at a time. Test termination before send, after submission and during copy. Reconcile by request ID where supported. Block ambiguous retries. Bound transient retries and stop on repeated lack of progress.
3. **Selective repair.** Fingerprint effective generation inputs independently of finishing. Persist immutable scene revisions. Reuse validated outputs across revisions. Extract a predecessor frame only on an explicit edge and retain authored references. In a 30-scene test, rerender scene 14 and verify unchanged checksums and zero new submissions for the other 29 independent scenes. Repeat with dependent scenes.
4. **Assembly.** Normalize time bases, resolution and audio layouts in bounded segments. Implement hard cuts first, then fades and dissolves with sample-aligned audio envelopes. Mix continuous music, ambience and ducking on the episode timeline. Stream QA and window AI upscaling before permitting long masters.
5. **Acceptance.** Generate synthetic episodes at 1, 20, 60 and 600 seconds. Require 14,400 frames and 28,800,000 timeline samples per channel at 24 FPS and 48 kHz for ten minutes. Account for codec priming. Verify decoded timestamps, sync, bounded memory, crash recovery, independent failures and reproducible assembly. Run a short live canary before a long GPU batch.

## 7.2 ? Episodic libraries

Add versioned shared characters, voices, outfits, locations, prop states, lighting, styles and themes. Measure identity drift, speaker similarity, pronunciation and continuity with consented evaluation material and human review.

## 7.3 ? Public release

Test clean installs on supported platforms, publish compatibility and resource matrices, audit source provenance and transitive licenses, select a license with the owner, scan full history and package contents, and require explicit approval before publication.
