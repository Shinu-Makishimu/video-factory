# Roadmap

## 7.1 Long H3 scenes

Automatic subdivision, frame continuation, retained references, clip receipts and frame-aligned assembly are implemented.

## 7.2 Multi-scene assembly and external audio

Implemented independent scene generation and reuse, selective regeneration, hard cuts, decoded MP3 and WAV timing, a continuous master and optional InfiniteTalk Single performance shots. See [verification](docs/verification.md) for test scope. Full-length artistic acceptance is pending.

## Next production checks

- Evaluate phoneme timing and fixed mouth placement across longer performances. Explore tracking for moving faces.
- Test multi-scene GPU recovery and identity consistency in a separately authorized long render.
- Add transitions with explicit audio envelopes, versioned character libraries and bounded upscaling.
- Verify clean installations and compatibility across supported platforms, review source provenance and licenses, then agree on a license before publication.
