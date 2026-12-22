# Author a scenario

Use UTF-8 JSON. [Schema v4](../schemas/scenario.v4.schema.json) defines fields and types. Unknown properties fail validation. [Short](../examples/short.json) shows generated footage and [finish](../examples/finish.json) shows independent post-processing.

## Project and scenes

Set `version` to 4. Supply `title`, optional string-valued `metadata`, total `duration_seconds` up to 600 and a nonempty `scenes` array. Scene IDs must be unique. Durations are in seconds. Scene durations sum to the total and action durations sum to their scene. Set `transition` to `cut` for execution. `fade`, `dissolve` and `previous_frame` are planning metadata for future assembly.

Map `assets` IDs to paths relative to the scenario. Supply ordered scene `references` with `asset`, `role` and `description`. Roles are `character`, `environment`, `prop` and `other`. Use a prop for a product. Bind `characters` by ID to `appearance` or `reference_assets`. Include the bound images as character references in every generated scene. Original images can be linked from multiple episode files.

An H3 scene needs `starting_frame` and `actions`. A `provided` start names an asset. `reference_only` omits the start and needs references. `generated` uses a Qwen opening, references and `opening_composition`. A start occupies picture 1. Otherwise references begin at picture 1. Each action needs `id`, `action` and `duration_seconds`. Add `actors`, `camera`, `lighting`, `emotion`, `initial_state` or `final_state`. Scene `props` supplies initial values. Action `transitions` must match each object's current `from` value before assigning `to`. Use `continuity` for string descriptions of clothing, placement and world state.

## Generation

Precedence from lowest to highest is [H3 defaults](../configs/h3.json), root `generation`, a named root `presets` entry selected by scene `preset`, then scene `generation`. Supply an integer `seed`. Defaults are WanGP H3 Ref2VA PDD, continuous, 1024 by 576, 24 FPS, eight steps, native sound and overlap 18. `aspect_ratio` must agree with the dimensions. Frame count is derived from exact duration unless explicitly supplied. A continuous window covers all frames.

Use `20.041666666666668` seconds for 481 frames. The current adapter limits requests to 107 through 737 frames of the form 5 + 17k. Dimensions must be multiples of 32 within 2048 squared pixels. Experimental `sliding_window` needs a shorter valid window, a starting image and overlap 1 + 17k. Actual acceptance depends on live validation. Segmented legacy jobs need manual splitting.

## Sound and export

- Scene `dialogue` contains `speaker`, `language`, `text` and optional `emotion`. The speaker names a character. H3 receives prompt direction for native speech and mouth movement. It has no separate speech-alignment guarantee. `native_audio` controls the audio requirement and default mix. Disabling it does not prevent H3 from synthesizing sound.
- `finish.source` selects existing footage. Match its video stream duration. Set `finish.mix.native` to 1 to keep its audio. The default is zero for supplied footage and one for native H3. Use `finish.dialogue` for timed external speech with `start`, `end`, `speaker` and `file` or text plus a voice from `finish.profiles`. Profile files resolve their own audio relative to their directory. Default lip sync is disabled. `post` requires a mouth rectangle per line. `native` here selects InfiniteTalk from an image with one or two speaker tracks at 25 FPS, separate from H3.
- `finish.music` accepts enabled file playback or a WanGP ACE-Step model with prompt, seed, duration and instrumental choice. `finish.effects` supports timed files or MMAudio prompts on ambient and effects buses. `finish.mix` sets gains, music ducking under external speech and optional LUFS normalization.
- `finish.output` supports width and height, fps, interpolation, `seedvr2` with seed for 2x output, overlays, timed dialogue SRT and burn-in. Configure an environment font for drawn text. Video is copied when no visual filter or encoding option is requested. Re-encoding defaults to libx264, CRF 18 and medium. Mixed sound uses AAC at 192k by default.
- `finish.qa` controls cut, freeze and silence thresholds and allowed silence intervals. The separate semantic inspector remains archived.

## Migration

Run `video-factory migrate old.json private/new.json` and validate the result. V2 maps to one scene. V3 embeds the linked generation document and voice profiles and retains the v3 finishing policy, which used the raw single-shot master. Standalone sources require ffprobe. Paths are rebased, with absolute fallback across drives. Review timing and sound before use. Migration preserves authored frame counts even when invalid for H3. It never rounds an old shot into a different duration.
