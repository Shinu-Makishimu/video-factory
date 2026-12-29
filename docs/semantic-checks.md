# Semantic scene checks

Set `vision_model` in `factory.local.json` to an installed Ollama vision model.
The optional `vision_endpoint` defaults to `http://127.0.0.1:11434`. Only HTTP
loopback addresses are allowed. A missing model or invalid reply produces an
unavailable warning and stops retakes. It never counts as a pass.

Add a nonempty `checks` array to a generated H3 scene in a v4 scenario.

```json
{
  "checks": [
    {"ask": "Is the box closed?", "is": true, "at": "start"},
    {"ask": "How many boxes are visible?", "is": 1, "at": "all"},
    {"ask": "Is the lid open?", "is": true, "weight": "prefer"}
  ]
}
```

Use a boolean or an integer from 0 to 99. The model sees the question and
answer type. The factory compares the answer locally.

- `end` (default) uses the last decodable frame. `start` samples about 0.1 seconds in.
- A number selects the nearest frame at that many seconds from scene start.
  Use a value from zero up to, but excluding, the scene duration.
- `all` samples five evenly spaced frames including both ends. Every sample
  must pass. The result records the first failing frame and its time in seconds.
- `[from, to]` samples four frames inside a span of seconds. The check fails when
  at least half of them do, which suits a moving mouth.

`"up_to": true` accepts any count not above `is`. `"confirm": true` asks a failed
question again six frames away and keeps the failure only if it repeats. The
discarded answer stays in `doubted`. `"cause": "portrait"` marks a fault that comes
from the character pictures. If the scene also has `opening_shows_cast`, every
following retake is generated without reference pictures. Directions set all of
these automatically.

Without a continuity policy or in report mode, failures produce warnings only.
In strict mode, a failed `must` (default) blocks the attempt and uses the existing
retry budget. A failed `prefer` alone never triggers a retake. If no attempt
passes, the factory ranks the original and technically eligible retries by
fewest failed must checks, then fewest failed preferences, then earliest attempt.
The selected clip supplies the next scene's opening when `previous_frame` is set.

Read `semantic` on the scene or single-scene status and in continuity attempt
receipts. Changing checks invalidates the cached answers without changing the
generation prompt or media key.
