# Video Factory

See the [7.5 continuity plan](docs/continuity-gate.md) for strict review, fresh renders and selective retries of existing runs.

Use the [7.6 and 7.7 revision CLI](docs/revisions.md) to compare runs, select existing takes, protect a performance and assemble an edit offline. The [revision plan](docs/revision-workflow.md) describes the wider roadmap.

[Timed dialogue, hybrid audio and environment review](docs/dialogue-and-environment.md)

Render one JSON scenario into an MP4 with independent H3 scenes, optional last-frame continuation, frame-accurate hard cuts and a continuous MP3 or WAV soundtrack. Projects can run up to 600 seconds. Existing footage can be mixed with generated scenes. InfiniteTalk can animate one singer with fixed or tracked context in selected shots.

## Install

Use Python 3.11 and FFmpeg with ffprobe, libx264 and AAC on PATH. Use a separate environment for inference. From the checkout in PowerShell run

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -e ".[dev]"
```

On Unix use `source .venv/bin/activate` for activation. The application uses no bundled model files.

## Try the CPU path

Create a two-second test signal in an empty example directory, or use the supplied example paths below. FFmpeg refuses to overwrite an existing input.

```sh
ffmpeg -n -f lavfi -i testsrc2=size=160x96:rate=25:duration=2 -f lavfi -i sine=duration=2 -c:v libx264 -c:a aac examples/input.mp4
video-factory validate examples/finish.json
video-factory render examples/finish.json
```

Read `final` for the MP4 and `qa` for the inspection report. Keep `run_id` for recovery. The original input remains untouched.

## Generate from an image

1. Set up a trusted [WanGP server](docs/provider.md) with local weights. Copy `configs/environment.example.json` to `factory.local.json` in your working directory and edit the paths and installed list.
2. Supply `examples/pier.png` and edit [the short scenario](examples/short.json). Use your own assets and clear rights to their use.
3. Check the request, then render. Only the last command submits inference.

```sh
video-factory doctor examples/short.json
video-factory validate examples/short.json
video-factory plan examples/short.json
video-factory render examples/short.json
```

`doctor` checks local prerequisites and the MCP tools. `validate` and `plan` work offline. Live model validation runs immediately before submission. See the [verification record](docs/verification.md) for test limits.

## Direct a film from one JSON file

The [studio window](docs/studio.md) (in Russian) covers the whole way in a browser: plot, direction, storyboard, filming and finished films. Its server is written in Rust.

`video-factory direct` takes shots, cast, places and props, draws and checks a storyboard, renders every shot, retakes mistakes and assembles the film. Start with [the example](examples/direction.json) and [the guide](docs/direction.md) (in Russian).

```sh
video-factory direct examples/direction.json --until lint
video-factory direct examples/direction.json --out films
```

## Write a scenario from a plot

`scenario-writer` turns a plot and reference pictures into a [direction file](docs/direction.md) using a local Ollama model. Check it with `video-factory direct direction.json --until lint`. See the [Russian guide](docs/scenario-writer.md) or the [chat prompt](docs/llm-scenario-prompt.md).

## Music videos

Copy [the example](examples/music-video.json) to `private/music-video.json`. Place your soundtrack and singer reference beside it. Edit the filenames, timing, framing, mouth coordinates and direction in JSON. The example expects a song longer than eight seconds. See [master audio and singing](docs/configuration.md#master-audio-and-singing) for the static-camera requirements and output codec.

```sh
video-factory validate private/music-video.json
video-factory doctor private/music-video.json
video-factory render private/music-video.json
```

The last command generates the scenes, extracts performance guides, applies mouth patches and exports one continuous soundtrack. Review the final MP4, scene receipts and QA before delivery.

## Run management

```sh
video-factory status
video-factory resume RUN_ID
video-factory rerender RUN_ID --scene pier
video-factory migrate old.json private/new.json
```

Replace RUN_ID with the 32-character identifier. Resume requires unchanged scenario and assets. Rerender creates a new run and regenerates the selected scene. Independent cached scenes are reused. A changed boundary frame invalidates a dependent continuation. For prompt or seed changes, edit the scenario and start a new render. Migration creates a new file. Validate it before rendering.

[Configuration](docs/configuration.md) | [Architecture](ARCHITECTURE.md) | [Troubleshooting](docs/troubleshooting.md) | [Dependency review](docs/dependencies.md)

## Develop

Run `python -m pytest -q`, `ruff check .`, `ruff format --check .` and `python scripts/audit_tree.py`. CI uses synthetic media and mocked inference. Keep local scenarios under `private/`. Plans, logs and manifests contain prompts and resolved paths. Review every staged file before sharing. No release license has been selected.

## Level 7.4 temporal repair

Run `video-factory repair RUN_ID` for a dry run or add `--policy preview` to test local corrections on a completed edit. Use `render SCENARIO --temporal preview` to run the same checks after a future render. [Temporal repair and blind review](docs/temporal-repair.md) describes the evidence, output files and limits.

## Level 7.3 continuity and repair

Use [continuity.json](examples/continuity.json) with your own keeper, shop and key PNGs. The second scene inherits the first scene's final prop state. The CLI still accepts v4 and uses the same render and resume commands. Read [configuration](docs/configuration.md) for tracks, thresholds and repair policies.

For a CPU run, use the 50-frame input from the example above, then run

```powershell
video-factory validate examples/stabilize.json
video-factory plan examples/stabilize.json
video-factory render examples/stabilize.json
```

Inspect the returned visual_qa, repairs and selected fields per scene. An empty repairs list can mean no matching failure. Always check unavailable and unverified before drawing conclusions. Optional inference needs separately installed [providers](docs/provider.md). [Verification](docs/verification.md) distinguishes synthetic tests, local GPU evidence and manual review.
