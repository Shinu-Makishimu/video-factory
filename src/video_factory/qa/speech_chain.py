"""Ordered speech alignment. Pure Python for both worker and factory."""

import json
import re
import unicodedata
from difflib import SequenceMatcher
from functools import lru_cache
from pathlib import Path

# Language knowledge lives in data. A language without an entry uses plain words.
RULES = json.loads(
    Path(__file__).with_name("speech_rules.json").read_text(encoding="utf8")
)
PAUSE = r"\.{2,}|[\u2026\u2013\u2014]|-(?=\s|$)"


def normalize(text):
    text = unicodedata.normalize("NFC", text).casefold()
    text = text.replace("\u2019", "").replace("'", "")
    return text.translate(str.maketrans(RULES["letters"]))


def words(text):
    return re.findall(r"[^\W_]+", normalize(text))


def language_rules(language, kind):
    return RULES["languages"].get(language, {}).get(kind, ())


def reactions():
    """Every known reaction. Language detection is unreliable on such sounds."""
    return {
        sound
        for rules in RULES["languages"].values()
        for sound in rules.get("reactions", ())
    }


def matches(expected, heard, variants):
    return len(expected) == len(heard) and all(
        a == b or b in variants.get(a, ()) for a, b in zip(expected, heard)
    )


def dialogue_words(text, language):
    equivalents = language_rules(language, "equivalents") or {}
    return [
        word for token in words(text) for word in equivalents.get(token, token).split()
    ]


def without_hesitation(text, language):
    """Return the words without fillers, then also without abandoned starts.

    A start is abandoned when the phrase begins again after a pause or filler.
    Its last word may be cut short or continued, as in "I... uh... I'm".
    """
    fillers = language_rules(language, "fillers")
    phrases = [[]]
    for part in re.findall(rf"{PAUSE}|[^\W_]+", normalize(text)):
        if part in fillers or re.fullmatch(PAUSE, part):
            phrases.append([])
        else:
            phrases[-1] += dialogue_words(part, language)
    spoken = [word for phrase in phrases for word in phrase]
    kept = []
    for phrase in phrases:
        for size in range(min(len(kept), len(phrase)), 0, -1):
            start = kept[-size:]
            if start[:-1] == phrase[: size - 1] and phrase[size - 1].startswith(
                start[-1]
            ):
                del kept[-size:]
                break
        kept += phrase
    return spoken, kept


def hesitation_only(expected, heard, language):
    """Whether two lines differ only by fillers or an abandoned start."""
    a, b = [without_hesitation(text, language) for text in (expected, heard)]
    return any(x == y for x in a for y in b)


def said(text):
    sounds = reactions()
    return [w for w in words(text) if w not in sounds]


def removals(spans, count):
    """List the parts of a take that may be surplus speech, largest first.

    Speech is only cut at pauses, and what stays must have time for every word.
    """
    if not 2 <= len(spans) <= 8:
        return []
    n = len(spans)
    kept = {tuple(range(i, j)) for i in range(n) for j in range(i + 1, n + 1)}
    kept |= {
        tuple(k for k in range(n) if not i <= k < j)
        for i in range(1, n)
        for j in range(i + 1, n)
    }
    choices = []
    for keep in kept - {tuple(range(n))}:
        edges = [i for i in range(1, n) if (i in keep) != (i - 1 in keep)]
        if any(spans[i][0] - spans[i - 1][1] < 0.18 for i in edges):
            continue
        length = sum(spans[i][1] - spans[i][0] for i in keep)
        if length >= count / 6:
            choices.append((length, keep))
    return [
        [spans[i] for i in range(n) if i not in keep] for _, keep in sorted(choices)
    ]


def once(heard):
    """Undo the loop a recognizer falls into on a short fragment."""
    for size in range(1, len(heard) // 2 + 1):
        if all(w == heard[i % size] for i, w in enumerate(heard)):
            return heard[:size]
    return heard


GLUED_LETTERS = 8


def plausible(piece, part):
    """Require at least half of each reading to agree, in order."""
    if not part or min(len(piece), len(part)) * 2 < max(len(piece), len(part)):
        return False
    common = sum(
        m.size
        for m in SequenceMatcher(
            None, piece, part, autojunk=False
        ).get_matching_blocks()
    )
    return 2 * common >= max(len(piece), len(part))


def embedded_line(part, pieces):
    """A long edge can make skipping a short line cheaper than keeping it."""
    for piece in pieces:
        # A couple of shared letters cannot establish a line inside a long span.
        if len(piece) < 5:
            continue
        size = len(piece)
        # A slurred line may be misheard by a letter or two.
        agree, start = max(
            (sum(a == b for a, b in zip(piece, part[i : i + size])), -i)
            for i in range(max(1, len(part) - size + 1))
        )
        start = -start
        stop = start + size
        if agree * 4 >= size * 3 and max(start, len(part) - stop) >= GLUED_LETTERS:
            return start, stop, piece
    return None


def unmatched(script, parts):
    """Align joined characters, allowing a free skip only at a span boundary.

    Each column holds the edit cost for that script prefix and the skipped
    spans. Keeping adjacent parts joins them even in the middle of a word.
    """
    target = "".join(script)
    row = [(j, ()) for j in range(len(target) + 1)]
    for i, part in enumerate(parts):
        skip = [(cost, ids + (i,)) for cost, ids in row]
        if not part:
            row = skip
            continue
        for char in part:
            previous = row
            row = [(previous[0][0] + 1, previous[0][1])]
            for j, expected in enumerate(target, 1):
                cost, ids = previous[j - 1]
                gap, missing = min(previous[j], row[-1])
                row.append(min((cost + (char != expected), ids), (gap + 1, missing)))
        row = [min(keep, drop, key=lambda x: x[0]) for keep, drop in zip(row, skip)]

    cost, skipped = row[-1]
    if not cost:
        return skipped, True, []

    kept = "".join(part for i, part in enumerate(parts) if i not in skipped)
    covered, aligned = set(), set()
    for a, b, size in SequenceMatcher(
        None, target, kept, autojunk=False
    ).get_matching_blocks():
        covered.update(range(a, a + size))
        aligned.update(range(b, b + size))

    # Compare against contiguous missing words, never the surrounding dialogue.
    missing = []
    start = 0
    for word in script:
        end = start + len(word)
        if len(covered.intersection(range(start, end))) * 3 < 2 * len(word):
            if missing and missing[-1][1] == start:
                missing[-1] = (missing[-1][0], end)
            else:
                missing.append((start, end))
        start = end
    pieces = [target[a:b] for a, b in missing]
    complete = not pieces and cost * 3 <= len(target)
    extra, glued = [], []
    offset = 0
    for i, part in enumerate(parts):
        if i in skipped:
            match = embedded_line(part, pieces)
            if match:
                first, stop, piece = match
                pieces.remove(piece)
            else:
                if not any(plausible(p, part) for p in pieces):
                    extra.append(i)
                continue
        else:
            hits = [j for j in range(len(part)) if offset + j in aligned]
            offset += len(part)
            if not hits:
                continue
            first, stop = hits[0], hits[-1] + 1
        if first >= GLUED_LETTERS:
            glued.append((i, 0, first))
        if len(part) - stop >= GLUED_LETTERS:
            glued.append((i, stop, len(part)))
    return tuple(extra), complete, glued


def ranked(choices, spans, heard, script, limit=4):
    """Put the removals first whose remaining parts, heard one by one, read as the script."""
    parts = [once(part) for part in heard]

    def distance(remove):
        kept = [w for s, part in zip(spans, parts) if s not in remove for w in part]
        row = list(range(len(script) + 1))
        for i, a in enumerate(kept, 1):
            last, row[0] = row[0], i
            for j, b in enumerate(script, 1):
                last, row[j] = row[j], min(row[j] + 1, row[j - 1] + 1, last + (a != b))
        return row[-1]

    scored = sorted(
        ((distance(c), i) for i, c in enumerate(choices)),
    )
    # A short part is often misheard on its own, so only hopeless ones are left out.
    return [choices[i] for d, i in scored if d <= max(3, len(script) / 2)][:limit]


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
