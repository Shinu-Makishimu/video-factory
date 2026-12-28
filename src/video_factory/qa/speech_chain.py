"""Ordered speech alignment. Pure Python for both worker and factory."""

import re
from functools import lru_cache


def words(text):
    return re.findall(
        r"[^\W_]+", text.casefold().replace("\u2019", "").replace("'", "")
    )


def matches(expected, heard, variants):
    return len(expected) == len(heard) and all(
        a == b or b in variants.get(a, ()) for a, b in zip(expected, heard)
    )


def dialogue_words(text, language):
    tokens = words(text)
    if language != "en":
        return tokens
    expanded = {"alright": ["all", "right"], "wanna": ["want", "to"], "ya": ["you"]}
    return [word for token in tokens for word in expanded.get(token, [token])]


def align(lines, spans, language, variants, recognize):
    """Require a full transcript and a unique partition into complete lines.

    Only a leading isolated region can be removed. Interior gaps are ambiguous.
    """
    if not 2 <= len(lines) <= len(spans) <= 12 or spans[-1][1] - spans[0][0] > 30:
        return None
    expected = [dialogue_words(line["text"], language) for line in lines]
    script = [token for line in expected for token in line]
    if not all(expected) or len(script) < 5:
        return None

    @lru_cache(None)
    def read(i, j):
        a, b = spans[i][0], spans[j - 1][1]
        check = recognize(a, b, language)
        if check["no_speech"] >= 0.45 or check["logprob"] <= -1:
            return [], ""
        return dialogue_words(check["heard"], language), check["heard"]

    whole, _ = read(0, len(spans))
    first = 0
    if not matches(script, whole, variants):
        if (
            len(spans) == len(lines)
            or spans[1][0] - spans[0][1] < 0.18
            or spans[0][1] - spans[0][0] < 0.45
            or not whole
        ):
            return None
        extra, _ = read(0, 1)
        if len(set(extra)) < 2 or any(
            matches(line, extra, variants) for line in expected
        ):
            return None
        first = 1
    retained, transcript = read(first, len(spans))
    if not matches(script, retained, variants):
        return None

    @lru_cache(None)
    def partition(k, i):
        if k == len(lines):
            return [()] if i == len(spans) else []
        choices = []
        limit = len(spans) - (len(lines) - k - 1)
        for j in range(limit if k == len(lines) - 1 else i + 1, limit + 1):
            heard, text = read(i, j)
            if not matches(expected[k], heard, variants):
                continue
            item = dict(start=spans[i][0], end=spans[j - 1][1], heard=text)
            for rest in partition(k + 1, j):
                choices.append((item, *rest))
                if len(choices) > 1:
                    return choices
        return choices

    choices = partition(0, first)
    if len(choices) != 1:
        return None
    return dict(
        lines=choices[0], transcript=transcript, remove=spans[0] if first else None
    )
