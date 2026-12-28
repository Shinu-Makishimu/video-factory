# Timed dialogue and environment review

Both speech checks include source-only scenes. Without a timed script, hybrid reports detected speech in those cuts as `unknown_script` and leaves the audio alone. The [revision plan](revision-workflow.md) describes how to retain script timing across edits.

The script check retries unusually sparse voice spans at shorter pauses and protects skipped speech that resembles missing words. Long unmatched prefixes or suffixes (`glued`) are advisory on finished takes, while sound-first selection prefers clean or successfully cleaned drafts before considering the shortest affected spans and finally drafts with separate extra voice.

This page describes default render behavior. [7.5 strict continuity](continuity-gate.md) optionally retries visual failures with alternative seeds. Check native speech again after regeneration.

Scenario v4 supports optional per-line timing. Bind each native dialogue line to one distinct action using `action_id`. The action sets the interval and describes movement. Keep the spoken words only in the dialogue entry. Action order defines playback order. If actors are listed, include the speaker. Use whole-frame boundaries. A generation boundary moves earlier to preserve a spoken action. Split an oversized speech into complete thoughts before planning. Legacy unbound dialogue still uses the earlier timing rules.

```json
{
  "actions": [{"id":"greeting","duration_seconds":3,"actors":["host"],"action":"The host waves."}],
  "dialogue": [{"action_id":"greeting","speaker":"host","language":"English","text":"Welcome back."}]
}
```

## Automatic hybrid preview

Use a private settings file to check the assembled movie, including the pauses before and after each bound line. The original run and scene cache stay intact. The default render command still uses the authored mix.

```sh
video-factory hybrid RUN_ID --config private/hybrid.json --report-only
video-factory hybrid RUN_ID --config private/hybrid.json
video-factory render scenario.json --hybrid private/hybrid.json
```

The last command runs the same pass after a successful render. Hybrid and temporal previews are independent. For a completed run, use the first two commands to avoid video regeneration. Each attempt gets its own directory under `runs/RUN_ID/hybrid/`. Read `result.json` and `before-report.json`. If there are edits, compare `preview.mp4` with the original and check `after-report.json`. Counts refer to flagged intervals, including uncertain ones. Every preview needs review even if the second check is clean. The factory never promotes it automatically.

Example private configuration with paths relative to the settings file

```json
{
  "model": "models/whisper-large-v3/model.safetensors",
  "weights": "models/MDX23C_D1581.ckpt",
  "yaml": "models/model_2_stem_061321.yaml",
  "voices": {
    "host": {
      "provider": "qwen3_tts_voicedesign",
      "language": "english",
      "voice": "Warm, relaxed adult voice",
      "seed": 104
    }
  }
}
```

* The worker uses the factory's WanGP Python unless you specify `python`. Optional `packages` adds a local package directory to that worker's import path. It needs PyTorch, NumPy, openai-whisper, silero-vad and safetensors. Use local multilingual Whisper .pt weights or Hugging Face large-v3 safetensors. Set `device` to `cpu` to override CUDA. Report-only mode only needs the recognition model and its dependencies.
* For a worker that already has PyTorch and torchaudio, install Silero separately with `python -m pip install --no-deps --target private/hybrid-tools silero-vad==6.3` and set `"packages": "hybrid-tools"` in `private/hybrid.json`. Local packages and models are not included in the repository. Each hybrid attempt runs fresh even when the input came from the native scene cache.
* To accept known recognition variants, set e.g. `"name_variants": {"Marin": ["Maren"]}`. Only single tokens at the expected position match. The transcript stays unchanged. Language disagreement alone flags a line for review. TTS also needs a text mismatch and sufficient voice and recognition evidence. The line language overrides the speaker's default where supported.
* Repair also uses audio-separator (tested with 0.36.1), ml-collections, PyYAML, soundfile and a compatible two-stem MDX23C checkpoint with its YAML. Supply trusted local models. Voice IDs match script speakers. Configure the corresponding factory TTS backend. Qwen3 Base takes a reference_audio file. VieNeu takes Vietnamese voice profiles. A missing voice profile or oversized replacement leaves that line for review.
* Supply timed actions and one action_id per spoken line. Alternatively use timed finish.dialogue entries with text and speaker. A scene with actions and no dialogue means silence, even if the action prose quotes words. For source-only edits set `script` to a separate timed scenario matching the exact scene IDs, order and durations. Verify the wording matches the chosen takes. Master soundtracks are excluded.
* The worker detects voice intervals and transcribes each line or pause independently with automatic language detection. Times are seconds in the assembled movie. Language is estimated per interval. Very short words, names, code switching inside a line, laughter and timing drift can fool the recognizer. Suspected spill into an adjacent interval, uncertain recognition and common reactions are held for review. Speaker identity and lip motion are not inferred.
* The mixer blends in the separated background near flagged speech and aligns synthesized audio to the longest detected utterance. Separation can leave bleed or attenuate effects. Preview audio uses 48 kHz stereo ALAC to avoid another lossy encode. Use a player that supports ALAC in MP4. By default video is stream-copied. To opt into local InfiniteTalk patches for replaced lines only, supply `"mouths": {"scene_id": {"action_id": {"speaker": "host", "roi": [100, 120, 80, 40], "prompt": "Natural speaking motion", "seed": 104}}}`. Coordinates are x, y, width and height in the assembled movie. Use only for a fixed, verified mouth position. This option generates video and requires configured InfiniteTalk weights.
* Before rendering, `--hybrid` checks settings, local paths, voice profiles and timeline compatibility. This does not load models or test inference.

### Interpreting the reports

* Language-specific matching lives in [speech_rules.json](../src/video_factory/qa/speech_rules.json), keyed by Whisper language code. `equivalents` lists spoken forms that count as the scripted words, `fillers` lists hesitation sounds and `reactions` lists sounds that are never removed automatically. The shared `letters` table folds spelling variants such as “ё” and “е”. Add a language there without changing code. A language without an entry compares plain words.
* Lines that differ only by fillers or by an abandoned start before a pause, as in “We... we should go”, are left for review in any language.
* If extra speech precedes a complete line, the worker checks for a separate first voice region and a gap of at least 180 ms. It transcribes the remaining audio again. Only a verified match permits replacing the leading region with its separated background, with up to 80 ms margin per side. `remove_prefix` gives the detected interval. Without confirmation the line stays for review. A boundary warning at the far end still blocks automatic selection of the preview.

* `start` and `end` always refer to the authored interval. When Silero detects speech continuing across a pause boundary within the same scene, the line may borrow up to 600 ms of that pause. `listen_start` and `listen_end` record the actual analysis and cleanup limits. Synthesized speech stays within the authored interval. Ambiguous boundaries, including speech across a cut or two lines, defer both sides for review. Whisper inputs are limited to 30 seconds.
* When detected and expected languages differ, the worker also decodes in the expected language if Whisper supports it. A matching second pass (`script_language_match`), a single substituted word or token similarity of at least 0.90 (`minor_difference`) keeps the native take for review. A line with no VAD evidence gets `no_vad_speech`. Even if the transcript is empty, the factory avoids inserting a voice at an unverified onset.
* Replacement gain follows the active RMS of the longest native voice region after background subtraction, with a peak limit. Check perceived volume by ear. The before report includes `gain_db` for replacements.
* `preview` keeps the attempted edit. `candidate` points back to the original if any edited interval still has issues, any interval gains a new issue, or an unedited interval has a changed transcript and remains flagged. Inspect `unresolved_edits` and `regressions` for start times. The `after` count describes the preview even when rejected.

## Manual hybrid workflow

1. Validate and produce the native performance first. Keep the original scenario and run ID.
2. For optional CPU transcription, install the speech extra with `python -m pip install -e ".[speech]"` and provide a local faster-whisper model directory including tokenizer.json. Run `video-factory audit-speech RUN_ID --model MODEL_DIRECTORY --language en`. The command reads completed H3 scene exports with an unchanged scenario and no master soundtrack. It writes JSON to stdout. Review the needs_review flag and zero-based script indices. Insertions can include repeats. Word comparison ignores case and punctuation. Recognition can miss errors or mishear names. It does not verify speaker identity, exact timing, lip motion or meaning.
3. In a sibling scenario copy add `"replacement_file": "takes/greeting.wav"` to an affected bound line. Supply a mono or stereo WAV or MP3 that fits the authored slot. Validate before starting a new run. Keep the original line and prompt unchanged so the episode cache can reuse matching H3 masters. Native sound, including ambience, is muted for the slot plus a 30 ms margin on each side. Listen for bleed and verify timing. Use a separately edited mix if the actual words extend beyond the slot. No automatic dubbing or lip correction occurs.
4. Use `video-factory rerender RUN_ID --scene SCENE_ID` for one explicit visual retry. A rerender can repeat a fixed seed. For a different sample change that scene seed in a sibling scenario and start a new run. Continuations can invalidate downstream cache entries. Default rendering does not retry speech findings. An inherited strict continuity policy can still retry eligible visual failures.

## Environment review

Add `"visual":{"environment_asset":"location","policy":"report","thresholds":{"environment":45}}` to a scene with a matching asset key. This compares the mean absolute difference of four corner median BGR colours against the reference, including frame zero, outside declared lighting and camera moves. Higher scores suggest a changed background. Calibrate with representative shots. Occlusion, black bars or grading can trigger false positives and similar palettes can hide changes. Use existing visual tracks for duplicate and disappearance checks when suitable. Check status warnings and scene visual reports before acceptance.
