# Timed dialogue and environment review

The current speech audit skips source-only scenes without actions. An edit made entirely from such scenes has no eligible scenes to transcribe. The [revision plan](revision-workflow.md) describes how to retain script timing across edits and check the assembled soundtrack.

This page describes default render behavior. [7.5 strict continuity](continuity-gate.md) optionally retries visual failures with alternative seeds. Check native speech again after regeneration.

Scenario v4 supports optional per-line timing. Bind each native dialogue line to one distinct action using `action_id`. The action sets the interval and describes movement. Keep the spoken words only in the dialogue entry. Action order defines playback order. If actors are listed, include the speaker. Use whole-frame boundaries. A generation boundary moves earlier to preserve a spoken action. Split an oversized speech into complete thoughts before planning. Legacy unbound dialogue still uses the earlier timing rules.

```json
{
  "actions": [{"id":"greeting","duration_seconds":3,"actors":["host"],"action":"The host waves."}],
  "dialogue": [{"action_id":"greeting","speaker":"host","language":"English","text":"Welcome back."}]
}
```

## Hybrid workflow

1. Validate and produce the native performance first. Keep the original scenario and run ID.
2. For optional CPU transcription, install the speech extra with `python -m pip install -e ".[speech]"` and provide a local faster-whisper model directory including tokenizer.json. Run `video-factory audit-speech RUN_ID --model MODEL_DIRECTORY --language en`. The command reads completed H3 scene exports with an unchanged scenario and no master soundtrack. It writes JSON to stdout. Review the needs_review flag and zero-based script indices. Insertions can include repeats. Word comparison ignores case and punctuation. Recognition can miss errors or mishear names. It does not verify speaker identity, exact timing, lip motion or meaning.
3. In a sibling scenario copy add `"replacement_file": "takes/greeting.wav"` to an affected bound line. Supply a mono or stereo WAV or MP3 that fits the authored slot. Validate before starting a new run. Keep the original line and prompt unchanged so the episode cache can reuse matching H3 masters. Native sound, including ambience, is muted for the slot plus a 30 ms margin on each side. Listen for bleed and verify timing. Use a separately edited mix if the actual words extend beyond the slot. No automatic dubbing or lip correction occurs.
4. Use `video-factory rerender RUN_ID --scene SCENE_ID` for one explicit visual retry. A rerender can repeat a fixed seed. For a different sample change that scene seed in a sibling scenario and start a new run. Continuations can invalidate downstream cache entries. Default rendering does not retry speech findings. An inherited strict continuity policy can still retry eligible visual failures.

## Environment review

Add `"visual":{"environment_asset":"location","policy":"report","thresholds":{"environment":45}}` to a scene with a matching asset key. This compares the mean absolute difference of four corner median BGR colours against the reference, including frame zero, outside declared lighting and camera moves. Higher scores suggest a changed background. Calibrate with representative shots. Occlusion, black bars or grading can trigger false positives and similar palettes can hide changes. Use existing visual tracks for duplicate and disappearance checks when suitable. Check status warnings and scene visual reports before acceptance.
