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

Verify Ref2VA pruned weights, eight-step PDD heads, audio VAE and the server's remaining dependencies. Then add `minimax_h3_ref2va_pruned_pdd` to `installed`. The detector checks selected file patterns and nonzero sizes. It cannot establish completeness or compatibility. For generated openings verify the Qwen Image 2.1 Turbo 8 Steps template for `edit_image` with references or `gen_image` without them and add `qwen_image`.

Optional identifiers include `vieneu`, `qwen3_tts_base`, `qwen3_tts_voicedesign`, `infinitetalk`, `infinitetalk_multi`, `mmaudio`, `ace_step_v1_5_turbo_lm_1_7b` and `seedvr2`. Enable only locally provisioned models. The worker launches external interpreters with Hugging Face offline flags. The service and third-party download mechanisms remain separately administered. Disable automatic downloads there before use. No installation or checkpoint is bundled.

Run `video-factory doctor scenario.json` and review the plan. Doctor reports NVIDIA visibility, required packages, writable folders and service discovery. It does not run inference. The generation client checks the live window plan and queue before submitting. Never point the factory at untrusted executable paths or a public MCP server.

Performance scenes require the installed `infinitetalk` Single model and its video-guided GUV mode. The external worker uses the configured WanGP interpreter. Sliding windows can save cumulative previews. When multiple files appear, only one file with the full requested frame count is acceptable. Check the worker log on failure. See [configuration](configuration.md#single-stationary-singer) for crop geometry and memory settings.
