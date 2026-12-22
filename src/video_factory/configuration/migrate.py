"""Collapse the authoring graph while preserving each declaring directory."""

import os
from pathlib import Path

from video_factory.storage import read

from . import check


def migrate(source, target):
    source, target = Path(source).resolve(), Path(target).resolve()
    doc = read(source)
    version = doc.get("version")
    if version not in (2, 3):
        raise ValueError("Expected version 2 or 3")
    check(doc, version)

    def relative(base, name):
        p = (base / name).resolve()
        try:
            return Path(os.path.relpath(p, target.parent)).as_posix()
        except ValueError:
            return p.as_posix()

    finish = {}
    if version == 3:
        finish = doc
        finish.pop("version")
        base = source.parent
        profiles = finish.get("profiles", {})
        if isinstance(profiles, str):
            path = (base / profiles).resolve()
            profiles = finish["profiles"] = read(path)
            profile_base = path.parent
        else:
            profile_base = base
        for profile in profiles.values():
            if "reference_audio" in profile:
                profile["reference_audio"] = relative(
                    profile_base, profile["reference_audio"]
                )
        for obj in [
            finish,
            finish.get("lip_sync", {}),
            finish.get("music", {}),
            finish.get("qa", {}),
            *finish.get("effects", []),
            *finish.get("dialogue", []),
        ]:
            for k in (
                "file",
                "image",
                "reference_audio",
                "source",
                "semantic_contract",
            ):
                if k in obj:
                    obj[k] = relative(base, obj[k])
        if "scenario" not in finish:
            if "source" in finish:
                from video_factory.postprocessing.media import info

                duration = info((target.parent / finish["source"]).resolve())[0]
            else:
                duration = finish["lip_sync"]["frames"] / 25
            return dict(
                version=4,
                title=source.stem,
                duration_seconds=duration,
                scenes=[dict(id="main", duration_seconds=duration, finish=finish)],
            )
        source = (base / finish.pop("scenario")).resolve()
        doc = read(source)
        check(doc, 2)
    doc.pop("version")
    title = doc.pop("title")
    assets = {k: relative(source.parent, v) for k, v in doc.pop("assets").items()}
    characters = doc.pop("characters", {})
    generation = doc.pop("generation")
    duration = generation.pop("duration_seconds")
    post = doc.pop("post_processing")
    if version == 3:
        # The old finisher discarded native tracks unless explicitly enabled.
        finish.setdefault("mix", {}).setdefault("native", 0)
    if version == 2:
        sound = post["soundtrack"]
        finish["mix"] = {"native": int(sound["mode"] == "native")}
        if sound["mode"] == "asset":
            finish["music"] = dict(
                enabled=True, provider="file", file=assets[sound["asset"]]
            )
        out = finish["output"] = dict(
            width=post["output_width"], height=post["output_height"]
        )
        caption = post["captions"]
        if caption["enabled"]:
            out["overlays"] = [
                dict(
                    start=0,
                    end=caption.get("duration_seconds", duration),
                    text=caption["text"],
                )
            ]
    return dict(
        version=4,
        title=title,
        assets=assets,
        characters=characters,
        generation=generation,
        duration_seconds=duration,
        scenes=[dict(id="main", duration_seconds=duration, finish=finish, **doc)],
    )
