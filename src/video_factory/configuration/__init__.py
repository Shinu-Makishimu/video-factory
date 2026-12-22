import jsonschema

from video_factory.storage import DATA, read


def check(data, version=4):
    schema = read(DATA / "schemas" / f"scenario.v{version}.schema.json")
    try:
        jsonschema.Draft202012Validator(schema).validate(data)
    except jsonschema.ValidationError as exc:
        raise ValueError(f"{exc.json_path}: {exc.message}") from exc
