# Author a scenario

Use UTF-8 JSON. [Schema v4](../schemas/scenario.v4.schema.json) defines fields and types. Unknown properties fail validation. [Short](../examples/short.json) shows generated footage and [finish](../examples/finish.json) shows independent post-processing.

## Project and scenes

Set `version` to 4. Supply `title`, optional string-valued `metadata`, total `duration_seconds` up to 600 and a nonempty `scenes` array. Scene IDs must be unique. Durations are in seconds. Scene durations sum to the total and action durations sum to their scene. Only hard cuts are supported. By default each scene starts independently. Set `previous_frame` to true to replace the declared starting strategy with the previous scene's last frame. It cannot be used on the first scene. The shared frame is discarded from the new clip. Use `cast` to select character IDs for a scene. An empty array leaves character bindings out of B-roll.

Map `assets` IDs to paths relative to the scenario. Supply ordered scene `references` with `asset`, `role` and `description`. Roles are `character`, `environment`, `prop` and `other`. Use a prop for a product. Bind `characters` by ID to `appearance` or `reference_assets`. Include the bound images of each selected character as character references. Original images can be linked from multiple episode files.

An H3 scene needs `starting_frame` and `actions`. A `provided` start names an asset. `reference_only` omits the start and needs references. `generated` uses Qwen with `opening_composition` and optional references. A start occupies picture 1. Otherwise references begin at picture 1. Each action needs `id`, `action` and `duration_seconds`. Add `actors`, `camera`, `lighting`, `emotion`, `initial_state` or `final_state`. Scene `props` supplies initial values. Action `transitions` must match each object's current `from` value before assigning `to`. Use `continuity` for string descriptions of clothing, placement and world state.

## Generation

Precedence from lowest to highest is [H3 defaults](../configs/h3.json), root `generation`, a named root `presets` entry selected by scene `preset`, then scene `generation`. Supply an integer `seed`. Defaults are WanGP H3 Ref2VA PDD, continuous, 1024 by 576, 24 FPS, eight steps, native sound and overlap 18. `aspect_ratio` must agree with the dimensions. Frame count is derived from exact duration unless explicitly supplied. A continuous window covers all frames.

Use `20.041666666666668` seconds for 481 frames. Each continuous H3 request uses a 124 to 481 frame window of the form 5 + 17k. The 737-frame provider request ceiling does not apply to window size. Scenes exceeding 481 frames including any incoming boundary use chained requests with up to 480 retained frames each by default. The next request starts from the last retained frame. Assembly removes that shared frame and matching audio samples, trims padding, then runs scene finishing once. Dialogue quoted in a timed action follows that action. When a line crosses a cut, words are divided in proportion to elapsed action time. Unmatched dialogue is assigned to the first clip. Leave `frame_count` and `window_frames` unset for mixed scene lengths unless you need explicit control. An explicit frame count must equal the retained timeline length. Dimensions must be multiples of 32 within 2048 squared pixels. Experimental `sliding_window` needs a shorter valid window, a starting image and overlap 1 + 17k up to 120. Actual acceptance depends on live validation. Segmented legacy jobs need manual splitting.

### Запись диалога до съёмки

В сценарии v4 добавьте в `generation` всего фильма, пресета или сцены
`"dialogue": "sound_first"` и при необходимости `"draft_limit": 6`
(целое число от 1, по умолчанию 6). Без этого режима съёмка не меняется.
Реплики остаются в `scenes[].dialogue`. Для них автоматически включается
`speech_check: "script"`. Нужны те же настройки распознавания речи, что
и для обычной проверки. Сцены без реплик и с `allow_extra` пропускают запись.

Для одной дорожки нужен один непрерывный запрос H3, до 481 кадра вместе
с начальным кадром продолжения. Для более длинной сцены разделите её на
шоты. Сочетания с `sliding_window` и `segmented` отклоняются при планировании.
В формате `sections` привяжите каждую реплику к действию через `action_id`.

Модель получает проверенную дорожку WAV в режиме `AS` без образцов голосов.
До сведения и обработки шагов фабрика сравнивает звук мастера с записью
на оставленном отрезке. В `speech.soundtrack` указаны разница длительности
в секундах (допуск 0,04), корреляция (от 0,98) и сдвиг в секундах (до 0,01).
Поле `level_ok` показывает, отличается ли энергия сигнала не более чем на 10 %.
При совпадении используются наблюдения пробы, при расхождении проверка
провалена. Если пробы не прошли проверку, фабрика возвращается к обычной
съёмке. Сбой задания провайдера требует обычного возобновления запуска.
Сводка проб находится в `sound_first` записи сцены в `status.json`.

## Storyboard identity checks

Set `"check_identity": true` in `factory.local.json` to enable this experimental
check with the configured `vision_model`. It defaults to off. Each visible cast
member's first portrait for the selected look is compared with the keyframe.
A clear mismatch counts as a failed must-check. Generated frames can retry
within the take budget. Supplied frames are only reported. An unavailable
check stops retries and leaves the frame ungraded.

With `PYTHONPATH=src`, run `python scripts/identity_calibration.py` to call the
model independently of the switch. It reads the configured `runs/productions`
or a directory supplied with `--productions`. Older boards need their sibling
`scenario.json` to recover portrait assignments. The script counts rejections
of assigned portraits as potential false alarms and rejections of one unrelated
portrait per eligible frame as hits. It excludes unavailable comparisons from
both rates. These labels assume the original frames are correct.

## Native H3 voice references

Set `characters.<id>.voice_reference` to a WAV or MP3 path relative to the scenario (2 to 15 seconds). Use a clean solo recording. Only supply a voice you have the rights to use.

Each clip uses up to three referenced speakers in order of first native `dialogue` line. Provide at least as many general scene `references` as voices. Start and end pictures do not count. Above 15 seconds combined, WanGP caps each sample at an equal share of 15 seconds. H3 uses the sample for timbre and generates the scripted words.

## Native speech checks

Set `speech_model` and `python` alongside `vision_model` in the trusted
`factory.local.json`. See [the example](../configs/environment.example.json).
Paths resolve relative to that file. Use a local multilingual Whisper `.pt`,
large-v3 `model.safetensors` or the directory containing that file.
The worker Python needs openai-whisper, PyTorch, NumPy, silero-vad and
safetensors for those weights. FFmpeg must be on PATH. Optional
`speech_packages` adds a local package directory to the worker import path.

Перед проверкой речи и поиском лишних слов фабрика запрашивает свободную
память через `nvidia-smi`. Для CUDA нужен удвоенный размер файла весов
(запас на перевод из FP16 в FP32) плюс `speech_reserve_mib` (по умолчанию
4096 МиБ). Для нескольких видеокарт берётся минимум. Если данных нет или
памяти мало, используется CPU. При ошибке CUDA фабрика дожидается выхода
процесса и повторяет проверку на CPU. На тишине Whisper не загружается.

В отчёте попытки поля `speech.device`, `device_reason` и `seconds`
описывают проверку вместе с запуском процесса и возможным повтором.
Для поиска лишних слов те же поля находятся в `speech.isolate`.
Значение `cache` означает чтение готового результата без запуска процесса.
Устройство не меняет ключ кэша. Обе ветки используют FP32, одинаковые
параметры декодирования и пороги. Старые записи CPU остаются пригодными.

При поиске лишних слов CUDA обрабатывает до `speech_batch_size` фрагментов
одинаковой длительности окна за раз (по умолчанию 4). Значение 1 включает
поочерёдную обработку, как на CPU. Нормализация каждого фрагмента отдельная.
Порядок вариантов и выбор первого совпадения сохраняются.

Для проверки после съёмки запустите из корня проекта в окружении фабрики
с настроенным `factory.local.json`:

```powershell
$env:PYTHONPATH = "src"
python scripts/listen_benchmark.py --cpu-batch .\speech.json .\surplus.json .\take.mp4
```

Укажите свои пути к входным заданиям или дублям. Для видео без задания
проверяется вся звуковая дорожка с автоопределением языка или с `--language`.
Для поиска лишних слов нужно задание с полями `script` и `language`.
Старые файлы `surplus.json` могли содержать только результат поиска.
Скрипт не использует кэш и не заменяет CUDA на CPU при сбое. Он выводит
время каждого запуска и все различия, включая дробные оценки. FP32
не гарантирует побитового совпадения на разном оборудовании. Повторите
с `--batch-size 1`, чтобы исключить влияние группировки. Флаг `--cpu-batch`
дополнительно сравнивает пакетную обработку на CPU с поочерёдной.

Add `"speech_check": "script"` to a generated v4 H3 scene to check the native
master before mixing. Omit the field to skip recognition. Without dialogue,
recognisable words fail the take. With dialogue, the check compares the ordered
words across the shot, tolerating one missing or substituted token per four
scripted tokens and a small insertion. Reordered words and missing lines fail.
Use `"speech_check": "allow_extra"` for background voices. Scripted words
are still required. Supply Whisper language names or codes in each line's
`language`. Bind multilingual lines with `action_id` to locate language changes.
Without a single language or timed changes the worker detects the language.

The `speech` report includes the transcript, differences, voice intervals,
recognition evidence and device choice. Only voice activity with no-speech
probability below 0.45 and average log probability above -1 counts. Laughter
and effects can still be misheard, and quiet words can be missed. Speaker
identity and exact delivery time are unchecked. The cache reuses recognition
for the same master content, listening windows and worker settings and compares
against the current script on every check.

Each failure counts as one [mandatory check](semantic-checks.md) for strict
retakes and best-take ranking. Report mode only warns. Missing configuration,
unreadable audio and worker failures produce an unavailable warning and stop
retakes without a pass.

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

## Optional v4 continuity fields

Existing scenarios need no conversion. The v2/v3 migration path stays in place. Top-level characters and assets remain canonical. Enable automatic binding with bible. Define locations and objects by name with description and optional reference_assets. Define cameras with description and optional static. In bible.initial set location and camera IDs, plus wardrobe, appearance and objects maps. These map character IDs to clothing or appearance text and object IDs to position/state text. Scene state overrides individual entries and persists into subsequent H3 scenes. Existing action transitions check from and carry to into later windows and scenes. Use cast to scope actors. The combined reference limit is nine. Use distinct scenes to change location, clothing or framing. See [the two-scene example](../examples/continuity.json).

Add visual to a scene to enable analysis. Frames are zero-based in the finished scene before episode normalization. Intervals include start and exclude end. Boxes use integer pixels [x,y,width,height]. For example

```json
{
  "static": true,
  "cuts": [48],
  "lighting_changes": [[10,18]],
  "tracks": [{"id":"case","frame":5,"box":[24,20,36,30],"min_score":0.94}],
  "policy":"failed",
  "attempts":2,
  "repairs":[
    {"kind":"colour","track":"case","start":0,"end":48,"strength":0.7,"smoothing":5},
    {"kind":"colour","start":48,"end":72,"box":[0,0,80,60]}
  ]
}
```

The default report policy never submits repairs. regions tries the listed intervals. failed tries rules overlapping findings, restricting colour attempts to exposure, colour or flicker. The attempt cap defaults to one, maximum eight. Rules run in order on the current selection. Colour strength ranges from zero to one and smoothing from one to 120 frames. Omit box and track for a whole-frame adjustment. A lost, ambiguous or drifting track blocks its regional edit. Mark cuts and intentional lighting changes explicitly. Brightness ramps cannot be inferred reliably.

Thresholds are positive numbers under thresholds. Defaults are background 0.4 (fraction of unmasked pixels changing by over 30 grey levels), camera 4 (translation in pixels), boundary 26 (mean luma difference), colour 14 (channel residual), exposure 20 (channel mean shift), flicker 9 (reversing channel change), drift 1.5 (relative box displacement) and appearance 35 (mean absolute difference of 16 by 16 BGR crops). Use appearance_asset for a matching canonical crop. No identity classifier is implied.

For CPU tracks the reference box is matched independently in every frame using one minus normalized RMS error, default 0.96. A template can reacquire after loss. Duplicate peaks are advisory. For SAM supply label instead of box, default minimum 0.7. Untracked frames are unobserved. Add matanyone true for propagation in both directions within a single shot. Split scenes at cuts for this provider. Alpha support capped by the seed score is a heuristic, not a calibrated probability. Set depth true for depth maps.

Set singing.tracked to true to follow a square face context from the first frame. For finish.lip_sync.mode post, supply tracked_face as a square pixel box on each desired dialogue line, plus its normal roi inside that box at line start. Fixed crops remain the default. Translation matching and ECC registration test surrounding context. They cannot guarantee mouth landmarks. Check alignment warnings and inspect the actual output.
