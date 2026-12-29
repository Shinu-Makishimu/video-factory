# Roadmap

This is a test project and active work ended in December 2026. The plans below are kept as a record.

## 8.3 Studio window

Delivered a [browser window](docs/studio.md) for the whole factory, with a Rust server and [Playwright tests](docs/testing.md). It replaces the desktop window of the scenario writer.

## 8.2 Direction to film

`video-factory direct` turns one [direction file](docs/direction.md) into a finished film: prop logic, one voice per character, a checked storyboard on a fixed set, filming between start and end keyframes, [semantic checks](docs/semantic-checks.md) with retakes, a music bed and delivery. Next, calibrate retakes on complete films and share cast libraries between episodes.

## Levels 7.6 to 8.1

The [revision CLI](docs/revisions.md) implements the 7.6 and 7.7 workflow. See the [revision and take management plan](docs/revision-workflow.md) for acceptance criteria and proposed levels 7.8 through 8.1.

| Level | Deliverable |
| --- | --- |
| 7.6 and 7.7 | Compare revisions, select, lock and approve takes from the CLI, plan dependencies, reuse existing masters and assemble an offline edit with traceable inputs. Donor lines are separate files prepared by the editor |
| 7.8 | Check speech activity, words and speaker evidence across generated and edited footage |
| 7.9 | Align sound events to reviewed markers and preview local edits |
| 8.0 | Validate intent before generation and calibrate semantic review |
| 8.1 | Compare candidates against the approved edit and support rollback |

The [semantic continuity plan](docs/semantic-continuity/plan.md) is delivered inside these levels: A in 7.5, B in 7.7 and 8.0, C in 7.6 and 8.1, D in 8.0.

## 7.5 Generic continuity checks

Follow the [development plan](docs/continuity-gate.md) for reference conflicts, incident summaries, blocking checks, bounded regeneration and historical recovery. Calibrate with varied durations, composition and camera direction before expanding automation to dialogue and identity.

## 7.4 Temporal review

The [temporal workflow](docs/temporal-repair.md) supports bounded local previews and blind review. Keep intentional cuts protected during pixel repair.

## 7.1 Long H3 scenes

Automatic subdivision, frame continuation, retained references, clip receipts and frame-aligned assembly are implemented.

## 7.2 Multi-scene assembly and external audio

Implemented independent scene generation and reuse, selective regeneration, hard cuts, decoded MP3 and WAV timing, a continuous master and optional InfiniteTalk Single performance shots. See [verification](docs/verification.md) for test scope. Full-length artistic acceptance is pending.

## Next production checks

- Evaluate phoneme timing and fixed mouth placement across longer performances. Validate tracked contexts on moving faces.
- Test multi-scene GPU recovery and identity consistency in a separately authorized long render.
- Add transitions with explicit audio envelopes, versioned character libraries and bounded upscaling.
- Choose the upscaler by a blind comparison with plain resizing on finished takes. Measure added noise, flicker and face changes, and ship none if none wins.
- Verify clean installations and compatibility across supported platforms, review source provenance and licenses, then agree on a license before publication.

## 7.3 Continuity and repair

Delivered project state, frame-indexed observations, scene QA, tracked compositing, bounded repair selection, CPU colour stabilization and an experimental disabled Ripple path. See the verification record for model-specific coverage.

Next evaluate MatAnyone drift, Depth Anything V2, calibrated Ripple and moving-singer landmark accuracy on real footage. Review false positives and rejected candidates with human reviewers. Tiled diffusion refinement, HDR, more upscalers and NAD decoder patching remain deferred.
