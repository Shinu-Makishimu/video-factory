"""Frame-level questions for a local Ollama vision model."""

import base64
import json
from fractions import Fraction
from pathlib import Path
from urllib.request import HTTPRedirectHandler, ProxyHandler, Request, build_opener

from video_factory.images import write_image
from video_factory.postprocessing.media import probe
from video_factory.providers.vision import frames
from video_factory.storage import digest, read, vision_endpoint, write

PROMPT_VERSION = 1
# Frames between a doubted answer and the second look.
NEAR = 6
# Frames looked at within a span of time.
SPREAD = 4
ENDPOINT = "http://127.0.0.1:11434"


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args):
        raise ValueError("Vision endpoint redirected")


def record(fields):
    return dict(
        type="object",
        properties=fields,
        required=list(fields),
        additionalProperties=False,
    )


def ask(images, questions, *, model, endpoint=ENDPOINT, keep_alive=0):
    url = vision_endpoint(endpoint)
    fields = {}
    prompts = []
    for i, q in enumerate(questions):
        kind = "boolean" if isinstance(q["is"], bool) else "integer"
        fields[f"q{i}"] = record(
            dict(reason=dict(type="string", minLength=1), answer=dict(type=kind))
        )
        prompts.append(f"q{i} ({kind}): {q['ask']}")
    message = dict(
        role="user",
        content="Use only visible evidence. For each question write one short sentence of visual evidence in reason before giving the answer. Return JSON.\n"
        + "\n".join(prompts),
        images=[base64.b64encode(Path(p).read_bytes()).decode("ascii") for p in images],
    )
    payload = dict(
        model=model,
        messages=[message],
        stream=False,
        think=False,
        keep_alive=keep_alive,
        options=dict(temperature=0, seed=42),
        format=record(fields),
    )
    request = Request(
        url + "/api/chat",
        json.dumps(payload).encode(),
        {"Content-Type": "application/json"},
    )
    opener = build_opener(ProxyHandler({}), NoRedirect())
    try:
        with opener.open(request, timeout=600) as response:
            body = json.load(response)
        if (
            body.get("error")
            or body.get("done") is False
            or body.get("done_reason") == "length"
        ):
            raise ValueError(body.get("error") or "incomplete response")
        rows = json.loads(body["message"]["content"])
        if not isinstance(rows, dict) or rows.keys() != fields.keys():
            raise ValueError(f"expected {len(fields)} answers")
        for key, field in fields.items():
            row = rows[key]
            kind = field["properties"]["answer"]["type"]
            if (
                not isinstance(row, dict)
                or list(row) != ["reason", "answer"]
                or not isinstance(row["reason"], str)
                or not row["reason"].strip()
                or type(row["answer"]) is not (bool if kind == "boolean" else int)
            ):
                raise ValueError(f"expected evidence then {kind} for {key}")
        return [rows[k] for k in fields]
    except (ValueError, KeyError, TypeError, AttributeError) as exc:
        raise ValueError(f"Invalid Ollama vision reply: {exc}") from exc


def verify(images, questions, **kw):
    answers = ask(images, questions, **kw)
    results = []
    for q, row in zip(questions, answers, strict=True):
        expected, answer = q["is"], row["answer"]
        results.append(
            dict(
                ask=q["ask"],
                expected=expected,
                answer=answer,
                passed=type(answer) is type(expected)
                and (answer <= expected if q.get("up_to") else answer == expected),
                reason=row["reason"],
                weight=q.get("weight", "must"),
                **({"cause": q["cause"]} if "cause" in q else {}),
            )
        )
    return results


def confirm(src, check, row, index, last, folder, **kw):
    """Ask a doubted question again a moment away. One blurred frame proves nothing."""
    near = index - NEAR if index >= NEAR else min(last, index + NEAR)
    image = folder / f"{index}-near.png"
    if not write_image(image, next(frames(src, near, near + 1, 1))[1]):
        raise ValueError(f"Cannot save frame {near}")
    again = verify([image], [check], **kw)[0]
    if not again["passed"]:
        return row
    return dict(again, doubted=dict(answer=row["answer"], reason=row["reason"]))


def sample(src, checks, folder, model, endpoint):
    stream = probe(src)[1]
    fps = float(Fraction(stream["avg_frame_rate"]))
    last = int(stream["nb_frames"]) - 1
    while last >= 0:
        try:
            end = next(frames(src, last, last + 1, 1))[1]
            break
        except ValueError:
            last -= 1
    else:
        raise ValueError("No decodable frames")
    groups = {}
    for i, q in enumerate(checks):
        at = q.get("at", "end")
        if at == "all":
            indices = [round(last * j / 4) for j in range(5)]
        elif isinstance(at, list):
            a, b = at
            indices = [
                min(last, round(fps * (a + (b - a) * (j + 1) / (SPREAD + 1))))
                for j in range(SPREAD)
            ]
        elif at == "end":
            indices = [last]
        else:
            indices = [min(last, round(fps * (0.1 if at == "start" else at)))]
        for index in dict.fromkeys(indices):
            groups.setdefault(index, []).append(i)

    results = [None] * len(checks)
    asked = [0] * len(checks)
    faults = [0] * len(checks)
    final = max(groups)
    for index, ids in sorted(groups.items()):
        image = folder / f"{index}.png"
        frame = end if index == last else next(frames(src, index, index + 1, 1))[1]
        if not write_image(image, frame):
            raise ValueError(f"Cannot save frame {index}")
        rows = verify(
            [image],
            [checks[i] for i in ids],
            model=model,
            endpoint=endpoint,
            keep_alive=0
            if index == final and not any(checks[i].get("confirm") for i in ids)
            else "5s",
        )
        for i, row in zip(ids, rows, strict=True):
            if checks[i].get("confirm") and not row["passed"]:
                row = confirm(
                    src,
                    checks[i],
                    row,
                    index,
                    last,
                    folder,
                    model=model,
                    endpoint=endpoint,
                    keep_alive="5s",
                )
            asked[i] += 1
            faults[i] += not row["passed"]
            if results[i] is None or (results[i]["passed"] and not row["passed"]):
                results[i] = dict(row, frame=index, seconds=round(index / fps, 6))
    for i, q in enumerate(checks):
        # A moving mouth opens and shuts, and a silent one may twitch once.
        if isinstance(q.get("at"), list):
            results[i].update(faults=faults[i], passed=faults[i] * 2 < asked[i])
    return results


def inspect(src, checks, config, cache):
    model = config.get("vision_model")

    def make(folder):
        results = sample(
            src, checks, folder, model, config.get("vision_endpoint", ENDPOINT)
        )
        path = folder / "semantic.json"
        write(path, results)
        return path

    try:
        if not model:
            raise ValueError("No vision_model configured")
        key = [digest(src), checks, model, PROMPT_VERSION]
        results = read(cache.stage("semantic", key, make))
        failed = [row["weight"] for row in results if not row["passed"]]
        return dict(
            results=results,
            failed_must=failed.count("must"),
            failed_prefer=failed.count("prefer"),
            unavailable=None,
        )
    except Exception as exc:
        return dict(
            results=[],
            failed_must=0,
            failed_prefer=0,
            unavailable=str(exc) or type(exc).__name__,
        )
