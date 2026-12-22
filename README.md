# Video Factory

Turn reference images and one JSON scenario into an MP4, or finish an existing clip independently. This alpha executes **one scene per run**. Planning supports multiple scenes up to 600 seconds total. H3 scenes over 737 frames are split into continuous clips using the configured window (default 481), the last retained frame and original references. Native audio is required for this path. Multi-scene assembly and selective episode repair are [next](ROADMAP.md).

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

## Run management

```sh
video-factory status
video-factory resume RUN_ID
video-factory rerender RUN_ID --scene pier
video-factory migrate old.json private/new.json
```

Replace RUN_ID with the 32-character identifier. Resume requires unchanged scenario and assets. Rerender makes a fresh run for the single scene. Migration creates a new file. Validate it before rendering.

[Configuration](docs/configuration.md) ? [Architecture](ARCHITECTURE.md) ? [Troubleshooting](docs/troubleshooting.md) ? [Dependency review](docs/dependencies.md)

## Develop

Run `python -m pytest -q`, `ruff check .`, `ruff format --check .` and `python scripts/audit_tree.py`. CI uses synthetic media and mocked inference. Keep local scenarios under `private/`. Plans, logs and manifests contain prompts and resolved paths. Review every staged file before sharing. No release license has been selected.
