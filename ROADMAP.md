# Roadmap: closed

This was a test project that explored generation done purely by LLMs. It was closed on 2026-12-29. Nothing else is planned. This page records what was delivered. The [verification record](docs/verification.md) says what each check covered.

| Level | Delivered |
| --- | --- |
| 7.1 | [Long H3 scenes](docs/configuration.md): automatic subdivision, frame continuation, retained references and frame-aligned assembly |
| 7.2 | Films of many scenes: independent generation and reuse, selective regeneration, hard cuts, continuous MP3 or WAV soundtrack, optional InfiniteTalk performance shots |
| 7.3 | [Continuity and repair](docs/configuration.md): project state, scene QA, tracked compositing, bounded repair and CPU colour stabilization. The Ripple path stayed experimental and disabled |
| 7.4 | [Temporal repair](docs/temporal-repair.md): local previews and blind review |
| 7.5 | [Strict continuity](docs/continuity-gate.md): blocking checks, limited retries, historical audits |
| 7.6 and 7.7 | [Revisions and takes](docs/revisions.md): compare runs, select, lock and approve takes, assemble an edit offline |
| 8.2 | [Direction to film](docs/direction.md): prop logic, one voice per character, a checked storyboard, filming, [semantic checks](docs/semantic-checks.md) with retakes, music and delivery. A local model [writes the direction](docs/scenario-writer.md) |
| 8.3 | [Studio window](docs/studio.md): the whole way in a browser, with a Rust server and [Playwright tests](docs/testing.md) |

Levels 7.8 to 8.1 were proposals and were not delivered as separate levels. Upscaling was not added either: early tries brought noise and artifacts.
