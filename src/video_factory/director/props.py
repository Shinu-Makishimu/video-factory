"""Turn short, visible prop states into questions about one frame."""

import re

HIDDEN = re.compile(
    r"\b(?:off[ -]?(?:screen|camera|frame|stage)|"
    r"(?:out of|outside) (?:the )?(?:frame|view|picture|shot|sight)|"
    r"hidden|obscured|concealed|invisible|behind the camera|out of focus|"
    r"absent|missing|gone|unseen|occluded|not|unknown|unclear)\b",
    re.I,
)
VAGUE = re.compile(
    r"\b(?:somewhere|unspecified|unchanged|as before|in place|in use|on standby|"
    r"in position|in the usual place|in (?:the )?background|or|maybe)\b",
    re.I,
)
VISIBLE = re.compile(
    r"(?:(?:wide|fully|half|partly|still) )?"
    r"(?:open|closed|shut|ajar|empty|full|filled|intact|broken|torn|folded|unfolded|"
    r"lit|unlit|upright|upside down|attached|detached|fastened|unfastened|worn|"
    r"held|hanging|lying|standing|sitting|resting|visible)\b|"
    r"(?:on|in|inside|under|beside|above|below|around|over|next to|in front of) \w",
    re.I,
)


def question_key(text):
    """Ignore punctuation, articles and incidental timing words."""
    return tuple(
        w
        for w in re.findall(r"[^\W_]+", text.casefold())
        if w not in {"the", "a", "an", "still", "now"}
    )


def authored(source):
    """Use the first answer and weight for a repeated question at the same time."""
    checks = []
    seen = set()
    for check in [
        *(dict(c, at="end") for c in source.get("end", {}).get("check", [])),
        *source.get("check", []),
    ]:
        key = check.get("at", "end"), question_key(check["ask"])
        if key not in seen:
            checks.append(check)
            seen.add(key)
    return checks


def skip_reason(state):
    if HIDDEN.search(state):
        return "not clearly visible"
    if (
        not VISIBLE.match(state)
        or VAGUE.search(state)
        or len(state.split()) > 10
        or re.search(r"[.;?!]", state)
    ):
        return "no simple visual state"


def subject_name(look, label):
    """Prefer a short visual description over an internal identifier."""
    subject = re.sub(r"^(?:a|an|one|the) ", "", look.strip().rstrip("."), flags=re.I)
    if not subject or len(subject.split()) > 6 or re.search(r"[,.;?!]", subject):
        return label
    return subject


def species(look):
    """Name what a character is, without the clothes and traits that follow."""
    noun = re.split(r"[,.;(]| (?:with|in|about|wearing|who) ", look.strip())[0]
    noun = re.sub(r"^(?:a|an|one|the) ", "", noun, flags=re.I)
    return " ".join(noun.split()[-6:]) or "character"


def anonymous(state, cast):
    """A model that sees one frame cannot know who carries which name."""
    for name in sorted(cast, key=len, reverse=True):
        words = re.escape(name).replace("_", "[ _]")
        state = re.sub(rf"\b(?:the )?{words}(?!\w)", "somebody", state, flags=re.I)
    return state


def prop_question(doc, name, state):
    """Return the automatic question and its equivalent wordings."""
    label = re.sub(r"[-_]+", " ", name)
    subject = subject_name(doc["props"][name]["look"], label)
    seen = anonymous(state, doc["cast"])
    keys = {
        question_key(f"Is the {n} {s}?")
        for n in (subject, label)
        for s in (state, seen)
    }
    return f"Is the {subject} {seen}?", keys


def shot_checks(doc, shot, required, notes):
    """Keep authored weights, even when an automatic check would be stricter."""
    source = shot["shot"]
    checks = authored(source)
    for name, value in shot["after"].items():
        state = value.strip().rstrip(".")
        where = f"shot {shot['id']}: prop {name} not checked automatically: "
        if not source.get("check_props", True):
            notes.append(where + "check_props is false")
            continue
        if reason := skip_reason(state):
            notes.append(where + reason)
            continue
        ask, keys = prop_question(doc, name, state)
        if any(
            c.get("at", "end") in ("end", "all") and question_key(c["ask"]) in keys
            for c in checks
        ):
            continue
        checks.append(
            {
                "ask": ask,
                "is": True,
                "at": "end",
                "weight": "must" if required else "prefer",
            }
        )
    return checks
