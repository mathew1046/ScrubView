"""Local evidence for a single model-selected operation. No session state or I/O."""

import re
from collections.abc import Mapping
from typing import NamedTuple

from .case import Case
from .models import Landmark
from .parser import (
    MAX_REFERENCE, MAX_ROTATION, MAX_STEP, NUMBER_WORDS, ApplyWindow, Capture, Clarify, OpenNumber, Orbit,
    ShowLandmark, SpokenAction, StepSlices, landmark_prompt, normalize, normalize_landmark,
)

_REPHRASE = "Please request one action with an explicit target, preset, direction, or report entry."
_NOTE_HINT = "To save a note, request the current view with one ‘with the note’ delimiter."
_AMBIGUOUS = re.compile(r"\b(?:and|or|then|also|but|instead|except|before|after|while|unless|if|not|no|never|"
                        r"without|rather|neither|nor)\b|n['’]t\b")
_CLAUSE = re.compile(r"(?:[\w \t]|(?<=\w)['’-](?=\w)|#(?=\d)|(?<=\d)°)+")
_FREE_TEXT = re.compile(r"\b(?:notes?|noting|saying|caption(?:ed)?|entitled|titled|annotation|comment|memo|text)\b")
_UNSUPPORTED = re.compile(r"\b(?:hide|conceal|delete|remove|erase|discard|overwrite|edit|rename|modify|replace|"
                          r"upload|download|email|export|share|publish|execute)\b")
# Asking how to do something, whether it is already the case, or for a
# clinical judgment is not authorization to change the viewer. “Where is ...”
# and “could you ...” can still request navigation directly.
_INQUIRY = re.compile(r"\bhow (?:to|(?:do|can|could|would|should) (?:i|we))\b|"
                      r"^(?:is|are|was|were|does|did|has|have|(?:do|can|could|should) i)\b|"
                      r"\b(?:need(?:s)? (?:surgery|treatment)|diagnos(?:is|e)|malignant|benign)\b")

# A capture is a write. Require a request *about the displayed view*, not just
# the word “save”, a dictated note, or a generic mention of a report.
_VIEW = re.compile(r"\b(?:(?:this|(?:the )?(?:current|displayed|rendered)) (?:3d |ct |camera )?"
                   r"(?:view|image|frame|angle|pose|scene|perspective|screen|display|slice)|"
                   r"what (?:i|we) (?:see|(?:am|are) (?:looking at|seeing)))\b")
_SAVE = re.compile(r"\b(?:save|bookmark|capture|store|keep|record|document|preserve|pin|archive|log|stash|"
                   r"remember|register|snapshot|attach|include|add|put|file) "
                   r"(?:(?:a |an |the )?(?:copy|snapshot|picture|record|reference) of )?$")
_WISH = re.compile(r"\b(?:want|need|would like|['’]d like) $")
_REPORT = r"(?:in|into|to|for) (?:the |my |our |this |a )?(?:teaching |case )?report"
_CAPTURE_TAIL = re.compile(rf"(?:{_REPORT}|for later|as a (?:reference|bookmark|report entry))?(?: ?please| ?now)?$")


def _capture_request(text: str) -> bool:
    view = _VIEW.search(text)
    if view is None:
        return False
    prefix, tail = text[:view.start()], text[view.end():].strip()
    # Unintroduced trailing prose after a capture might itself be a private note.
    return bool(_CAPTURE_TAIL.fullmatch(tail) and (
        _SAVE.search(prefix) or (_WISH.search(prefix) and re.match(_REPORT, tail))
    ))


class _Name(NamedTuple):
    kind: str
    id: str
    start: int
    end: int


def _mentioned(text: str, case: Case) -> set[_Name]:
    hits = set()
    for item in (*case.manifest.landmarks, *case.manifest.window_presets):
        if isinstance(item, Landmark):
            kind = "SHOW_LANDMARK"
            names = {key(s) for s in (item.id, item.label, *item.aliases) for key in (normalize, normalize_landmark)}
        else:
            kind, names = "SET_WINDOW", {normalize(item.id), normalize(item.label)}
        for name in names - {""}:
            for match in re.finditer(rf"(?<!\w){re.escape(name)}(?!\w)", text):
                hits.add(_Name(kind, item.id, *match.span()))
    return hits


# Guard the edges of the *noun phrase*, not an entire vocabulary of acceptable
# utterances. “the liver mass” must not select an alias “mass” in another case;
# likewise “find Gamma near Alpha” does not request the named landmark Alpha.
_RELATION = re.compile(r"\b(?:near|beside|between|alongside|behind|adjacent to|next to|in front of|versus)\b|\bby @")
_LEFT_EDGE = re.compile(r"(?:\b(?:the|a|an|target|landmark|named|called|marker|on|to|at|of|is|where|me|us|"
                        r"use|try|apply|show|find|select|bring|frame|display|focus|locate) $|"
                        r"\b(?:you|we|please|to|let['’]s) (?:\w+ly )?\w+ $)")
_RIGHT_EDGE = re.compile(r"(?:\b(?:for|into|in|on|at|to|from|of|with|is|would|could|should|can|might|"
                         r"please|now|here|there|looks?|lies|sits|\w+ed|visible|again|up|window|preset|mode)\b)")
_DEICTIC = re.compile(r"\b(?:target|mark|it)\b")
_LOOKUP = re.compile(r"\b(?:show|find|select|jump to|focus on) (.+)$|\bbring (.+) into view$")


def _whole_name(text: str, start: int, end: int) -> bool:
    left, right = text[:start], text[end:].strip()
    return (not left or bool(_LEFT_EDGE.search(left))) and (not right or bool(_RIGHT_EDGE.match(right)))


_ORDINALS = {word: n for n, word in enumerate("zeroth first second third fourth fifth sixth seventh eighth ninth tenth".split())}
_NUMBERS = NUMBER_WORDS | _ORDINALS
_NUMBER = re.compile(r"\b(?:[0-9]+(?:st|nd|rd|th)?|" + "|".join(sorted(_NUMBERS, key=len, reverse=True)) + r")\b")
_BAD_QUANTITY = re.compile(r"\b(?:minus|negative|plus|point|half|quarter|hundred|thousand|million|billion|dozen|"
                           r"couple|few|several|radians?|pixels?|millimet(?:er|re)s?|mm|cm)\b")
_SLICE = re.compile(r"\b(?:slices?|planes?)\b")
_ANGLE = re.compile(r"\b(?:degrees?|rotate|orbit|turn|swing|spin|pivot)\b|°")
_ENTRY = re.compile(r"\b(?:entry|reference|bookmark|snapshot|capture)\b")
_OPEN = re.compile(r"\b(?:open|reopen|restore|recall|retrieve|revisit|view|show|display|see|load|bring up|"
                   r"pull up|return to|go (?:back )?to|take me (?:back )?to)\b")
_SLICE_DIR = ({"forward", "forwards", "next", "ahead", "advance"},
              {"back", "backward", "backwards", "previous", "rewind", "retreat"})
_ANGLE_DIR = ({"right", "clockwise", "cw"}, {"left", "counterclockwise", "anticlockwise", "ccw"})
_ABSOLUTE = re.compile(r"\b(?:absolute|heading|azimuth|bearing|axis)\b|\b(?:to|at|from|until|towards?) "
                       r"(?:(?:the|a|an|angle|position|of) )*#?<n>|\b(?:slice|plane|index) (?:number )?#?<n>")


class _Count(NamedTuple):
    value: int
    ordinal: bool
    shape: str  # the source with exactly that number replaced by <n>


def _count(text: str) -> _Count | None:
    matches = list(_NUMBER.finditer(text))
    if len(matches) != 1:
        return None
    match, = matches
    word = match[0]
    ordinal = word in _ORDINALS
    if word in _NUMBERS:
        value = _NUMBERS[word]
    else:
        digits = word.rstrip("stndrh")
        ordinal = digits != word
        digits = digits.lstrip("0") or "0"
        if len(digits) > len(str(MAX_REFERENCE)):
            return None
        value = int(digits)
        if ordinal:
            suffix = "th" if 11 <= value % 100 <= 13 else {1: "st", 2: "nd", 3: "rd"}.get(value % 10, "th")
            if not word.endswith(suffix):
                return None
    shape = text[:match.start()] + "<n>" + text[match.end():]
    return _Count(value, ordinal, shape) if 1 <= value <= MAX_REFERENCE and not _BAD_QUANTITY.search(shape) else None


def _direction(text: str, sides: tuple[set[str], set[str]]) -> int:
    words = set(text.split())
    return int(bool(words & sides[0])) - int(bool(words & sides[1]))


class _Evidence(NamedTuple):
    text: str
    name: _Name | None
    deictic: bool
    count: _Count | None


def _inspect(command: str, note: str | None, case: Case) -> _Evidence | Clarify:
    # Check signs, punctuation and clause breaks *before* alias normalization
    # can turn “-30” into “30”. A comma setting off “please” is not a second action.
    raw = command.strip().rstrip(".!?").casefold()
    raw = re.sub(r"^please,\s*|,\s*(?:please|thank you)$", "", raw).strip()
    if len(command) + len(note or "") > 2000:
        return Clarify(message=_REPHRASE)
    # Only elide a conjunction *inside a recognized number*, never between requests.
    raw = re.sub(r"\bone hundred and ([a-z]+)\b", lambda m: (
        "one hundred " + m[1] if m[1] in NUMBER_WORDS and 0 < NUMBER_WORDS[m[1]] < 100 else m[0]
    ), raw)
    if (not _CLAUSE.fullmatch(raw) or _AMBIGUOUS.search(raw) or _UNSUPPORTED.search(raw)
            or re.search(r"\b(?:the the|target target)\b", raw)):
        return Clarify(message=_REPHRASE)
    text = normalize(raw)
    text = re.sub(r"(?<=\d)(?=degrees?\b)", " ", text)
    if (_FREE_TEXT.search(text) or note is not None and (
        not note.strip() or "\x00" in note or re.search(r"(?<!\S)with\s+(?:the\s+)?note\b", note, re.I)
        or not _capture_request(text)
    )):
        return Clarify(message=_NOTE_HINT)
    if (view := _VIEW.search(text)) and _SAVE.search(text[:view.start()]) and not _capture_request(text):
        return Clarify(message=_NOTE_HINT)

    name = None
    operand = text
    if hits := _mentioned(text, case):
        start, end = min(h.start for h in hits), max(h.end for h in hits)
        covering = [h for h in hits if (h.start, h.end) == (start, end)]
        # “Liver” may be nested in “Liver mass”; neither separate mentions nor a
        # preset/landmark collision may be resolved by the model's preference.
        if len(covering) != 1 or len({h.kind for h in hits}) != 1:
            return Clarify(message=_REPHRASE)
        name, = covering
        operand = text[:start] + "@" + text[end:]
        if (_RELATION.search(operand) or not _whole_name(text, start, end)
                or name.kind == "SHOW_LANDMARK" and re.search(r"\b(?:window|preset)\b", operand)
                or name.kind == "SET_WINDOW" and re.search(r"\b(?:landmark|marker|target)\b", operand)):
            return Clarify(message=_REPHRASE)

    deictics = list(_DEICTIC.finditer(operand))
    deictic = (name is None and len(deictics) == 1 and _whole_name(text, *deictics[0].span())
               and bool(re.search(r"\b(?:show|find|focus|frame|bring|jump|select|center|centre|where|locate)\b", text)))
    count = _count(operand)
    slice_unit, angle = _SLICE.search(operand), _ANGLE.search(operand)
    if slice_unit or angle or _ENTRY.search(operand):
        if count is None and (_NUMBER.search(operand) or _BAD_QUANTITY.search(operand)):
            return Clarify(message=_REPHRASE)
        if count and (slice_unit or angle) and (
            count.ordinal or count.value > (MAX_STEP if slice_unit else MAX_ROTATION) or _ABSOLUTE.search(count.shape)
        ):
            return Clarify(message=_REPHRASE)
    elif name is None and not deictic and (lookup := _LOOKUP.search(text)):
        return Clarify(message=landmark_prompt(case, lookup[1] or lookup[2]))
    return _Evidence(text, name, deictic, count)


def preflight(command: str, note: str | None, case: Case) -> SpokenAction | None:
    """Screen ambiguities and note boundaries before disclosing the instruction."""
    evidence = _inspect(command, note, case)
    return evidence if isinstance(evidence, Clarify) else None


def ground_intent(command: str, note: str | None, proposal: Mapping[str, str | int], case: Case) -> SpokenAction:
    """Check the *selected* operation against local evidence; never fill in a model guess."""
    unclear = Clarify(message=_REPHRASE)
    kind = proposal.get("type")
    if kind == "CLARIFY":
        return unclear
    evidence = _inspect(command, note, case)
    if isinstance(evidence, Clarify):
        return evidence
    text, name, deictic, count = evidence
    if _INQUIRY.search(text):
        return unclear
    if name is not None:
        if note is None and name.kind == kind:
            if kind == "SHOW_LANDMARK" and proposal == {"type": kind, "landmark_id": name.id}:
                return ShowLandmark(label=name.id)
            if kind == "SET_WINDOW" and proposal == {"type": kind, "preset_id": name.id}:
                return ApplyWindow(label=name.id)
        return unclear
    if kind == "CAPTURE_VIEW":
        return Capture(note=note or "") if proposal == {"type": kind} and _capture_request(text) else unclear
    if note is not None:
        return unclear
    if kind == "SHOW_LANDMARK" and deictic and proposal == {"type": kind, "landmark_id": "target"}:
        return ShowLandmark(label="target")  # resolved using the selected marker by the reducer
    if kind == "OPEN_REFERENCE" and count and _ENTRY.search(text) and _OPEN.search(text):
        if re.search(r"(?:<n> (?:saved |report )*(?:entry|reference|bookmark|snapshot|capture)\b|"
                     r"\b(?:entry|reference|bookmark|snapshot|capture) (?:number(?:ed)? )?#?<n>)", count.shape):
            if type(proposal.get("number")) is int and proposal == {"type": kind, "number": count.value}:
                return OpenNumber(number=count.value)
    if kind == "STEP_SLICES" and _SLICE.search(text) and not _ANGLE.search(text):
        # Only an explicitly adjacent, singular slice implies a count of one.
        value = (count.value if count and re.search(r"<n> (?:slices?|planes?)\b", count.shape) else
                 1 if not count and re.search(r"\b(?:next|previous|back) (?:slice|plane)\b", text) else 0)
        offset = _direction(text, _SLICE_DIR) * value
        if offset and type(proposal.get("offset")) is int and proposal == {"type": kind, "offset": offset}:
            return StepSlices(offset=offset)
    if kind == "ORBIT_3D" and count and _ANGLE.search(text) and not _SLICE.search(text):
        shape = count.shape
        if re.search(r"<n>(?: degrees?\b|°)|\brotate (?:left|right) <n>$|\brotate <n> (?:left|right)$", shape):
            direction = _direction(re.sub(r"\b(counter|anti) clockwise\b", r"\1clockwise", text), _ANGLE_DIR)
            degrees = direction * count.value
            if degrees and type(proposal.get("degrees")) is int and proposal == {"type": kind, "degrees": degrees}:
                return Orbit(degrees=degrees)
    return unclear
