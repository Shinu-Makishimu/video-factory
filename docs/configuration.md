# Author a scenario

Use UTF-8 JSON. [Schema v4](../schemas/scenario.v4.schema.json) defines fields and types. Unknown properties fail validation. [Short](../examples/short.json) shows generated footage and [finish](../examples/finish.json) shows independent post-processing.

## Project and scenes

Set `version` to 4. Supply `title`, optional string-valued `metadata`, total `duration_seconds` up to 600 and a nonempty `scenes` array. Scene IDs must be unique. Durations are in seconds. Scene durations sum to the total and action durations sum to their scene. Only hard cuts are supported. By default each scene starts independently. Set `previous_frame` to true to replace the declared starting strategy with the previous scene's last frame. It cannot be used on the first scene. The shared frame is discarded from the new clip. Use `cast` to select character IDs for a scene. An empty array leaves character bindings out of B-roll.

Map `assets` IDs to paths relative to the scenario. Supply ordered scene `references` with `asset`, `role` and `description`. Roles are `character`, `environment`, `prop` and `other`. Use a prop for a product. Bind `characters` by ID to `appearance` or `reference_assets`. Include the bound images of each selected character as character references. Original images can be linked from multiple episode files.

An H3 scene needs `starting_frame` and `actions`. A `provided` start names an asset. `reference_only` omits the start and needs references. `generated` uses Qwen with `opening_composition` and optional references. A start occupies picture 1. Otherwise references begin at picture 1. Each action needs `id`, `action` and `duration_seconds`. Add `actors`, `camera`, `lighting`, `emotion`, `initial_state` or `final_state`. Scene `props` supplies initial values. Action `transitions` must match each object's current `from` value before assigning `to`. Use `continuity` for string descriptions of clothing, placement and world state.

## Generation

Precedence from lowest to highest is [H3 defaults](../configs/h3.json), root `generation`, a named root `presets` entry selected by scene `preset`, then scene `generation`. Supply an integer `seed`. Defaults are WanGP H3 Ref2VA PDD, continuous, 1024 by 576, 24 FPS, eight steps, native sound and overlap 18. `aspect_ratio` must agree with the dimensions. Frame count is derived from exact duration unless explicitly supplied. A continuous window covers all frames.

Use `20.041666666666668` seconds for 481 frames. Each continuous H3 request uses a 124 to 481 frame window of the form 5 + 17k. The 737-frame provider request ceiling does not apply to window size. Scenes exceeding 481 frames including any incoming boundary use chained requests with up to 480 retained frames each by default. The next request starts from the last retained frame. Assembly removes that shared frame and matching audio samples, trims padding, then runs scene finishing once. Dialogue quoted in a timed action follows that action. When a line crosses a cut, words are divided in proportion to elapsed action time. Unmatched dialogue is assigned to the first clip. Leave `frame_count` and `window_frames` unset for mixed scene lengths unless you need explicit control. An explicit frame count must equal the retained timeline length. Dimensions must be multiples of 32 within 2048 squared pixels. Experimental `sliding_window` needs a shorter valid window, a starting image and overlap 1 + 17k up to 120. Actual acceptance depends on live validation. Segmented legacy jobs need manual splitting.

## Sound and export

- Scene `dialogue` contains `speaker`, `language`, `text` and optional `emotion`. The speaker names a character. H3 receives prompt direction for native speech and mouth movement. It has no separate speech-alignment guarantee. `native_audio` controls the audio requirement and default mix. Disabling it does not prevent H3 from synthesizing sound.
- `finish.source` selects existing footage. Match its video stream duration. Set `finish.mix.native` to 1 to keep its audio. The default is zero for supplied footage and one for native H3. Use `finish.dialogue` for timed external speech with `start`, `end`, `speaker` and `file` or text plus a voice from `finish.profiles`. Profile files resolve their own audio relative to their directory. Default lip sync is disabled. `post` requires a mouth rectangle per line. `native` here selects InfiniteTalk from an image with one or two speaker tracks at 25 FPS, separate from H3.
- `finish.music` accepts enabled file playback or a WanGP ACE-Step model with prompt, seed, duration and instrumental choice. `finish.effects` supports timed files or MMAudio prompts on ambient and effects buses. `finish.mix` sets gains, music ducking under external speech and optional LUFS normalization.
- `finish.output` supports width and height, fps, interpolation, `seedvr2` with seed for 2x output, overlays, timed dialogue SRT and burn-in. Configure an environment font for drawn text. Video is copied when no visual filter or encoding option is requested. Re-encoding defaults to libx264, CRF 18 and medium. Mixed sound uses AAC at 192k by default.
- `finish.qa` controls cut, freeze and silence thresholds and allowed silence intervals. The separate semantic inspector remains archived.

## Master audio and singing

See [the music scenario](../examples/music-video.json). Use `soundtrack.file` for a mono or stereo WAV or MP3. Omitting the project duration uses the decoded track through its last sample. Optional `soundtrack.start_seconds` and a numeric project duration select an excerpt for testing. Use `"duration_seconds": "remaining"` on the last scene or last action to fill its parent. Inputs over 600 seconds need an explicit shorter selection.

The project frame rate defaults to 24. Supply both generation dimensions for a fixed canvas, otherwise the first finished scene determines its size. Different aspect ratios are letterboxed. The planner rounds cumulative endpoints once, so cuts cannot accumulate rounding errors. A track can end between frames. The video ends at the nearest frame and the soundtrack keeps its exact sample count.

Master mode mutes all scene audio. Omit scene finishing dialogue, effects, music and other lip modes. The final MP4 carries ALAC at the original sample rate using decoded 24-bit PCM. This preserves the song without time stretching or regenerating vocals. It can quantize higher precision sources. Use an ALAC-capable player. Without a master, scene mixes and silent gaps are joined and encoded as AAC.

### Single stationary singer

Use one visible, front-facing singer with a fixed camera, a consistent supplied starting image and minimal head movement. Add `singing` only on performance scenes. Omission disables it. Set the following values in source pixels before assembly.

| Field | Meaning |
|---|---|
| `face` | Square context as [left, top, side], containing the face throughout |
| `mouth` | [left, top, width, height] in full-frame coordinates, inside the context |
| `prompt`, `seed` | InfiniteTalk direction and reproducible seed |
| `resolution`, `steps`, `strength`, `memory_profile` | Optional square guide size, inference steps, video denoising and WanGP memory profile. Defaults are 384, 30, 0.65 and 5 |

Use even coordinates. Avoid occlusion, additional faces in the crop, resizing and camera movement. The video-guided Single worker receives a 25 fps face crop and the scene's own soundtrack interval. Only the feathered mouth patch is composited back. The generated soundtrack is discarded. This fixed region does not track motion. Check a short excerpt for head drift, tooth detail and syllable timing. Instrumental passages may also drive mouth movement. Use B-roll or omit singing for those passages.

## Migration

Run `video-factory migrate old.json private/new.json` and validate the result. V2 maps to one scene. V3 embeds the linked generation document and voice profiles and retains the v3 finishing policy, which used the raw single-shot master. Standalone sources require ffprobe. Paths are rebased, with absolute fallback across drives. Review timing and sound before use. Migration preserves authored frame counts even when invalid for H3. It never rounds an old shot into a different duration.
