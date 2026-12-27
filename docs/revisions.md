# Editing a revision with 7.6 and 7.7

Use the same factory configuration as the original runs. Keep the revision JSON private. It includes local paths, script, media hashes and decisions. Never delete a parent or cache file referenced by a revision.

## Compare and choose

Use a completed or blocked run as the primary edit. Repeat `--parent` to add alternatives. Older runs need the original scenario at its recorded path. New renders also save a private script snapshot. Put editor-prepared WAV or MP3 files under the updated scenario's directory. Run these commands from the project root, substituting your own IDs and paths.

```powershell
video-factory revise $run private/story.json --parent $other --dry-run
video-factory revise $run private/story.json --parent $other --output private/edit.json
video-factory takes private/edit.json --scene lobby
video-factory select private/edit.json --scene lobby --component picture --take $take --reason "Keep the entrance"
video-factory select private/edit.json --scene lobby --component native --take $mix --reason "Keep the original room tone"
video-factory select private/edit.json --scene lobby --component dialogue --action greeting --file private/line.wav --reason "Clearer greeting"
video-factory lock private/edit.json --scene lobby --component picture --range 0 1 --reason "Keep first gesture"
video-factory apply-revision private/edit.json
```

Copy the full key from the `takes` object for each selection. The first parent's matching master is the default. A rename uses `--map-scene old=new`. Use the new scene ID in `--map-action lobby:old=new`. Quote `"lobby:old=first,second"` for a split. Repeat mapping options as needed. Resolve ambiguous matches when creating the revision. Each output file must be new and outside the runs directory.

The comparison reports half-open frame and sample intervals, work, review needs and upper bounds on H3 video and generated opening requests. Conditional scenes contribute to the bound. This command has no automatic retries. Finish models appear separately. Use `--reviewer VERSION` to distinguish a new QA pass. A pending continuation compares the decoded retained tail with the recorded opening. Explicit selections and locks preserve the chosen take across a changed join.

## Audio and review

- `native` selects a whole mixed track. A separate recording for a bound dialogue action must fit its slot. The mixer mutes native audio over the slot with a 30 ms margin on either side.
- For a prepared mixed line add `--donor $mix --interval 2.0 2.8` to the dialogue file selection. The range is in donor seconds. Listen to both edges for changes in ambience. The editor supplies the extracted file.
- `effects` selects one replacement effects track and `music` selects a music file. A `soundtrack` selection applies across the whole episode and requires the existing sample rate and sufficient length. It excludes all other audio.
- Lock ranges use local seconds. Selection replaces the entire component, so even a partial lock prevents switching the whole take. Use `unlock` with the same scene and component and a reason.
- Review the export, both neighboring joins and any uncertain openings. Record each decision with `video-factory approve private/edit.json --scene lobby --note "Reviewed the entrance and both joins"`. A later substitution can make this approval stale. Run `apply-revision` again for the updated review status.

## Execution and recovery

After a successful generation, `apply-revision` appends a `generated` decision to the private revision file. The new master appears in `takes` and becomes the selected picture. Its native sound follows the picture when the mix uses native audio, unless you selected or locked a separate track. A new picture can invalidate approvals for either neighbor. Review the export before approving those scenes again.

Approval alone reuses the verified export and writes a separate review record. Retained edits undergo visual analysis without repeating repairs. Analysis requiring depth or model-based tracking needs `--allow-provider` on the first pass. The updated workflow uses a new cache key so older reports missing visual findings are recomputed.

The default apply command works offline. If a changed request or model-dependent finish needs inference, review the plan and use `apply-revision private/edit.json --allow-provider`. Generated footage needs review. Do not resubmit uncertain provider jobs until their receipts are reconciled.

The JSON response points to the final file and QA. Under the configured runs directory, `revisions/<revision digest>/export.json` records scene inputs, action times, join measurements and approval status. Repeat the same command after an interruption. It verifies the selected inputs and completed outputs before reuse. Restore changed or missing evidence, or make a new selection after unlocking. The [schema](../schemas/revision.v1.schema.json) and decision replay guard the record. Rebuild the revision if the scenario, parents or tool configuration change.

Synthetic coverage lives in [test_revisions.py](../tests/test_revisions.py). It uses FFmpeg and a fake provider. Technical measurements cannot certify acting, speaker identity or a seamless edit.
