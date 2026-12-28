import jsonschema

from video_factory.storage import DATA, read


def check(data, version=4, kind="scenario"):
    schema = read(DATA / "schemas" / f"{kind}.v{version}.schema.json")
    try:
        jsonschema.Draft202012Validator(schema).validate(data)
    except jsonschema.ValidationError as exc:
        where = exc.json_path
        if kind == "direction" and len(exc.path) >= 3 and exc.path[0] == "shots":
            shot = data["shots"][exc.path[1]]
            if "id" in shot:
                where = f"shot {shot['id']}: {where}"
        raise ValueError(f"{where}: {exc.message}") from exc
