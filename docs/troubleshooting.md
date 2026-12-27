# Troubleshooting

| Symptom | Action |
|---|---|
| Missing asset | Check the declaring JSON directory, image readability and exact identifier spelling. |
| Frame timing rejected | Use an exact frame count divided by FPS. At 24 FPS, 20 seconds gives 480 frames and fails this H3 profile. |
| Doctor fails on a CPU host | Inspect individual checks. File-only finishing needs FFmpeg and ffprobe but can run without WanGP or NVIDIA. |
| Provider changed settings | Compare the plan against model, seed, FPS, steps, input roles and effective window count before retrying. |
| Busy provider or lock | Wait for the coordinating job to finish. Use the same lock path for cooperating clients. |
| Interrupted request | Read the run's image or video JSON. If submitted, search the provider by request ID. Never blindly resubmit. Automatic recovery accepts returned or saved receipts only. Preserve any recovered output and use a separate source-only scenario if needed. |
| WanGP job failed | The provider finished the job and reported failure. Fix the cause, then resume. The next attempt submits a new job and keeps the old receipt as video-failed-ID.json or image-failed-ID.json. |
| Inputs changed | Restore the original bytes for resume or create a new run. Keep old attempts for comparison. |
| Worker failure | Inspect stage error JSON, metrics and backend log. Verify model files, configured interpreter and local dependencies. |
| Completed with flags | Inspect flagged times, listen and review identity, pronunciation and articulation. Cuts, lighting effects and silence can be intentional. |

Status records the last persisted state. An interrupted process may still show running. Check the provider and process before resuming. JSON errors on stderr include nested causes.
