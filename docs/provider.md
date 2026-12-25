# WanGP setup

Use an already provisioned, trusted WanGP installation. The reference environment ran revision `9d25c601`. The service must expose the streamable HTTP MCP tools `wangp_validate`, `wangp_generate` and `wangp_templates`. The PyCharm development server is independent.

Copy [environment.example.json](../configs/environment.example.json) to `factory.local.json` in the launch directory or set `VIDEO_FACTORY_CONFIG` to its path. Paths resolve relative to that file. Keep credentials out of scenarios and Git.

| Key | Meaning |
|---|---|
| `endpoint` | Trusted WanGP MCP URL |
| `outputs` | Existing local folder mapped to the server's `@outputs` root |
| `runs`, `lock` | Factory run folder and shared coordinator lock file |
| `wan`, `revision` | WanGP root with `ckpts` and a revision string for cache invalidation |
| `installed` | Operator-verified list of ready model identifiers |
| `overrides` | Optional runtime override string. The tested profile used `memory_profile=1` |
| `python`, `weights` | Existing WanGP interpreter and auxiliary model folder containing `SeedVR2` and `mmaudio` |
| `voice_python`, `voice_home` | VieNeu interpreter and prepared Hugging Face cache |
| `font` | Local font covering every caption glyph |

### Automatic startup

`render`, `resume` and `rerender` start WanGP on the first MCP request if the configured local port is closed. Set `python`, `wan` and `outputs` and use an endpoint such as `http://127.0.0.1:8000/mcp`. The factory also accepts `localhost` for automatic startup. Other hosts, HTTPS and custom paths require an externally managed server.

The factory launches `wgp.py --mcp` on IPv4 loopback, waits up to three minutes for the listener and checks the required tools. Server output appends to `wangp-server.log` under `runs`. The factory stops its own process on completion, failure or Ctrl+C. It leaves existing listeners alone. `doctor` checks an already running server and can report it offline before a render.

Verify Ref2VA pruned weights, eight-step PDD heads, audio VAE and the server's remaining dependencies. Then add `minimax_h3_ref2va_pruned_pdd` to `installed`. The detector checks selected file patterns and nonzero sizes. It cannot establish completeness or compatibility. For generated openings verify the Qwen Image 2.1 Turbo 8 Steps template for `edit_image` with references or `gen_image` without them and add `qwen_image`.

Optional identifiers include `vieneu`, `qwen3_tts_base`, `qwen3_tts_voicedesign`, `infinitetalk`, `infinitetalk_multi`, `mmaudio`, `ace_step_v1_5_turbo_lm_1_7b` and `seedvr2`. Enable only locally provisioned models. The worker launches external interpreters with Hugging Face offline flags. The service and third-party download mechanisms remain separately administered. Disable automatic downloads there before use. No installation or checkpoint is bundled.

Run `video-factory doctor scenario.json` and review the plan. Doctor reports NVIDIA visibility, required packages, writable folders and service discovery. It does not run inference. The generation client checks the live window plan and queue before submitting. Never point the factory at untrusted executable paths or a public MCP server.

Performance scenes require the installed `infinitetalk` Single model and its video-guided GUV mode. The external worker uses the configured WanGP interpreter. Sliding windows can save cumulative previews. When multiple files appear, only one file with the full requested frame count is acceptable. Check the worker log on failure. See [configuration](configuration.md#single-stationary-singer) for crop geometry and memory settings.

## Offline visual providers

Install the project dependencies including OpenCV headless. The FFmpeg build needs libx264rgb for lossless intermediate edits. Use trusted local wan and python paths. No checkpoint installer is provided. The subprocess loads WanGP modules read-only with explicit weight paths, offline Hugging Face settings and bytecode writes disabled. The factory lock serializes jobs. Ensure other GPU consumers leave enough memory.

| Request | Files relative to WanGP ckpts |
|---|---|
| SAM text prompt | sam3/sam3.1_multiplex_bf16.safetensors and sam3/bpe_simple_vocab_16e6.txt.gz |
| MatAnyone | mask/config.json and mask/matanyone.safetensors plus the SAM seed |
| Depth Anything V2 Large | depth/depth_anything_v2_vitl.pth |

The worker resets MatAnyone memory every 96 frames and stops a direction on empty foreground. Depth uses raw model output and a shared min/max range per authored shot. Missing files and provider exceptions appear under unavailable. A failed request supplies no positive semantic result.

## Experimental Ripple

Disabled by default. The local configuration must declare both ripple and ltx2_25_22B_distilled installed, set revision, and point ripple_calibration to a trusted JSON record. That record requires the matching revision, digests as an ordered array of SHA-256 strings for the installed base and LoRA, offset as integer 0 or 1 and evidence identifying a measured timing test. Only enable after verifying all dependencies locally and disabling remote downloads on the server. The factory checks the local defaults file, a unique base under ckpts, a unique LTX25_Ripple_v11.safetensors, and live wangp_validate settings and guide resolution before submission. Ambiguous submissions require inspection of submission/video.json.

An example rule is `{"kind":"ripple","start":0,"end":48,"reference":"edited","description":"Keep the green trim","seed":73,"multiplier":1.2}`. Use a same-size first-frame edit from assets. One shot, integer FPS, dimensions divisible by 32, maximum 2088960 pixels. The 1 to 480 source frames follow the still and pad to 9 through 481 frames of length 8n+1. The adapter trims using the calibrated offset and remuxes the source audio. A zero delay requires independent evidence that the edited first frame corresponds to source frame zero. Ripple was tested with a mock provider only.

See [upstream and model notices](provenance.md).
