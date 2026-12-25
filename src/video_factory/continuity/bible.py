"""Resolve authored state without learning from generated pixels."""

from copy import deepcopy

from PIL import Image


def resolve(doc, scene, state, assets):
    book = doc["bible"]
    delta = scene.pop("state", {})
    for key, value in delta.items():
        if isinstance(value, dict):
            state.setdefault(key, {}).update(value)
        else:
            state[key] = value
    before = deepcopy(state)
    refs = scene.setdefault("references", [])

    def attach(entry, role, name):
        for asset in entry.get("reference_assets", []):
            if asset not in assets:
                raise ValueError("Unknown canonical asset " + asset)
            if not any(r["asset"] == asset and r["role"] == role for r in refs):
                refs.append(
                    dict(
                        role=role,
                        asset=asset,
                        description=name + " " + entry.get("description", ""),
                    )
                )

    chars = doc.get("characters", {})
    if state.get("appearance", {}).keys() - chars.keys():
        raise ValueError("Unknown appearance character")
    if state.get("wardrobe", {}).keys() - chars.keys():
        raise ValueError("Unknown wardrobe character")
    for name in sorted(scene.get("cast", chars)):
        attach(chars[name], "character", name)
        if look := state.get("appearance", {}).get(name):
            scene.setdefault("constraints", []).append(
                name + " current appearance: " + look
            )
        if outfit := state.get("wardrobe", {}).get(name):
            scene.setdefault("constraints", []).append(f"{name} wears {outfit}")
    if place := state.get("location"):
        location = book["locations"][place]
        attach(location, "environment", place)
        scene["environment"] = " ".join(
            [location["description"], scene.get("environment", "")]
        ).strip()
    if camera := state.get("camera"):
        spec = book["cameras"][camera]
        scene["camera"] = " ".join(
            [spec["description"], scene.get("camera", "")]
        ).strip()
        if "visual" in scene:
            scene["visual"].setdefault("static", spec.get("static", False))
    props = scene.setdefault("props", {})
    for name, position in sorted(state.get("objects", {}).items()):
        entry = book["objects"][name]
        attach(entry, "prop", name)
        if name in props and props[name] != position:
            raise ValueError("Change persistent props via state")
        props[name] = position
        scene.setdefault("constraints", []).append(name + ": " + entry["description"])
    if len(refs) > 9:
        raise ValueError("Too many canonical references")
    for action in scene["actions"]:
        for name, change in action.get("transitions", {}).items():
            if name in state.get("objects", {}):
                state["objects"][name] = change["to"]
    return dict(start=before, end=deepcopy(state), changes=delta)


def visual_plan(scene, assets, files, count):
    cfg = scene["visual"]

    def bind(item, key):
        if key in item:
            path = assets[item[key]]
            with Image.open(path) as im:
                im.verify()
            item[key] = path
            item["sha256"] = files[path]

    bind(cfg, "environment_asset")
    ids = set()
    for t in cfg.get("tracks", []):
        if t["id"] == "$depth" or t["id"] in ids or t.get("frame", 0) >= count:
            raise ValueError("Invalid track id or frame")
        ids.add(t["id"])
        if t.get("matanyone") and "label" not in t:
            raise ValueError("MatAnyone needs SAM label")
        bind(t, "appearance_asset")
    for k in cfg.get("cuts", []):
        if not 0 < k < count:
            raise ValueError("Cut outside scene")
    for a, b in cfg.get("lighting_changes", []):
        if not a < b <= count:
            raise ValueError("Invalid lighting interval")
    for r in cfg.get("repairs", []):
        if not r["start"] < r["end"] <= count:
            raise ValueError("Invalid repair interval")
        if "track" in r and (
            r["track"] not in ids or "box" in r or r["kind"] != "colour"
        ):
            raise ValueError("Choose one known track for colour")
        if r["kind"] == "ripple":
            if (
                not {"seed", "reference"} <= r.keys()
                or "box" in r
                or set(r) & {"strength", "smoothing"}
            ):
                raise ValueError("Ripple needs seed, reference and whole frames")
            if any(r["start"] < c < r["end"] for c in cfg.get("cuts", [])):
                raise ValueError("Ripple cannot span a cut")
            bind(r, "reference")
        elif set(r) & {"reference", "seed", "description", "model", "multiplier"}:
            raise ValueError("Unexpected colour setting")
    for item in cfg.get("tracks", []) + cfg.get("repairs", []):
        if "box" in item and min(item["box"][2:]) < 2:
            raise ValueError("Empty region")
    if cfg.get("policy", "report") != "report" and not cfg.get("repairs"):
        raise ValueError("Specify repair intervals")
    return cfg
