"""Offline, whole-utterance grammar and the shared typed command vocabulary."""

import re
from typing import Annotated, Literal

from pydantic import AfterValidator, ConfigDict, Field

from .case import Case
from .models import ImmutableModel


class _Action(ImmutableModel):
    model_config = ConfigDict(strict=True)


def _nonzero(value: int) -> int:
    if value == 0:
        raise ValueError("A movement must be nonzero.")
    return value


MAX_STEP = 100
MAX_ROTATION = 180
MAX_REFERENCE = 2**31 - 1  # References are numbered within a session's integer revision count.


class ShowLandmark(_Action):
    type: Literal["SHOW_LANDMARK"] = "SHOW_LANDMARK"
    label: str = Field(min_length=1)


class StepSlices(_Action):
    type: Literal["STEP_SLICES"] = "STEP_SLICES"
    offset: Annotated[int, Field(ge=-MAX_STEP, le=MAX_STEP), AfterValidator(_nonzero)]


class Orbit(_Action):
    type: Literal["ORBIT_3D"] = "ORBIT_3D"
    degrees: Annotated[int, Field(ge=-MAX_ROTATION, le=MAX_ROTATION), AfterValidator(_nonzero)]


class ApplyWindow(_Action):
    type: Literal["SET_WINDOW"] = "SET_WINDOW"
    label: str = Field(min_length=1)


class Capture(_Action):
    type: Literal["CAPTURE_VIEW"] = "CAPTURE_VIEW"
    note: str


class OpenNumber(_Action):
    type: Literal["OPEN_REFERENCE"] = "OPEN_REFERENCE"
    number: int = Field(ge=1, le=MAX_REFERENCE)


class Unsupported(_Action):
    type: Literal["UNSUPPORTED"] = "UNSUPPORTED"
    message: str


class Unrecognized(Unsupported):
    """No deterministic rule claimed this instruction. Same wire shape as Unsupported."""


class Clarify(_Action):
    type: Literal["CLARIFY"] = "CLARIFY"
    message: str


class Unavailable(_Action):
    type: Literal["UNAVAILABLE"] = "UNAVAILABLE"
    message: str


SpokenAction = Annotated[
    ShowLandmark | StepSlices | Orbit | ApplyWindow | Capture | OpenNumber | Unsupported | Clarify | Unavailable,
    Field(discriminator="type"),
]


def fallback_eligible(action: SpokenAction) -> bool:
    return isinstance(action, Unrecognized)


def normalize(text: str) -> str:
    """Normalize a case alias, never a numeric argument or dictated note."""
    return " ".join(text.casefold().replace("-", " ").strip().rstrip(".?!").split())


def normalize_landmark(text: str) -> str:
    return normalize(text).removeprefix("the ").removeprefix("target ")


_NOTE = re.compile(r"(?<!\S)with\s+(?:the\s+)?note\b", re.IGNORECASE)
# A colon may touch the note; one separator after the delimiter is syntax.
# Additional indentation and line breaks belong to the note, just like trailing spaces.
_AFTER_NOTE = re.compile(r"[^\S\r\n]*:(?:\r\n|\s)?|\r\n|\s")
_NOTE_HINT = "Use one ‘with the note’ delimiter followed by the text to save."


def split_note(transcript: str) -> tuple[str, str | None]:
    """Split once on the explicit delimiter, without rewriting the user's note."""
    marker = _NOTE.search(transcript)
    if marker is None:
        return transcript, None
    separator = _AFTER_NOTE.match(transcript, marker.end())
    if separator is None:
        raise ValueError(_NOTE_HINT)
    prefix, note = transcript[:marker.start()], transcript[separator.end():]
    if not prefix.strip() or not note.strip() or _NOTE.search(note):
        raise ValueError(_NOTE_HINT)
    # Every character after the delimiter is data, even punctuation, line breaks,
    # command-like words, and trailing spaces. Do not normalize or unquote it.
    return prefix, note


def extract_note(transcript: str) -> str | None:
    """Return the original note span, None if absent, or raise ValueError for an invalid span."""
    return split_note(transcript)[1]


_CAPTURE = re.compile(r"(?:add this view to (?:the )?report|save (?:this|the current) view)")
_SHOW = re.compile(r"(?:show|find|jump to|select) (.+)")
_STEP_LEAD = re.compile(r"(?:go to (?:the )?)?(?:next|previous|back)\b")
_STEP = re.compile(r"(?:go to (?:the )?)?(next|previous|back)(?: (.+))? slices?")
_ROTATE_FIRST = re.compile(r"rotate (left|right) (.+)")
_ROTATE_LAST = re.compile(r"rotate (.+) (left|right)")
_DEGREE_SUFFIX = re.compile(r"(?: |(?<=[0-9]))degrees?$")
_WINDOW = re.compile(r"use (?:the )?(.+) window")
_OPEN = re.compile(r"(?:open|restore) (?:saved )?(?:reference|report entry) #?(.+)")
_DEICTIC = {"target", "mark", "it"}
_STRAY_HYPHEN = re.compile(r"(?<!\w)-|-(?!\w)")

# Inspect the instruction only. A conjunction or sentence separator is not an
# invitation to silently pick one clause, and a negated request must not be applied.
_AMBIGUOUS = re.compile(
    r"[,;:.!?/\\|&+]|\b(?:and|or|then|also|but|instead|except|before|after|while|unless|if|not|no|never|"
    r"without|rather|neither|nor)\b|n['’]t\b"
)
_SINGLE = "Please give one instruction at a time."
_TARGET = "Choose a named target from this case."
_PRESET = "Choose a display preset from this case."
_STEP_RANGE = f"Choose a slice count between 1 and {MAX_STEP}."
_ANGLE_RANGE = f"Choose a rotation between 1 and {MAX_ROTATION} degrees."
_ENTRY = "Choose a positive, whole report entry number."
_HELP = "Try showing a named target, rotating right 30 degrees, or saving this view."

_ONES = ("zero one two three four five six seven eight nine ten eleven twelve thirteen fourteen fifteen "
         "sixteen seventeen eighteen nineteen").split()
_TENS = "twenty thirty forty fifty sixty seventy eighty ninety".split()
NUMBER_WORDS = {word: number for number, word in enumerate(_ONES)}
for _n, _word in enumerate(_TENS, 2):
    NUMBER_WORDS[_word] = 10 * _n
    NUMBER_WORDS.update({f"{_word} {unit}": 10 * _n + i for i, unit in enumerate(_ONES[1:10], 1)})
NUMBER_WORDS.update({f"one hundred {word}": 100 + n for word, n in NUMBER_WORDS.items() if n})
NUMBER_WORDS["one hundred"] = 100


def _number(text: str, limit: int) -> int | None:
    if text.isascii() and text.isdecimal():
        # Never pass an unbounded decimal string to int(); the API and this pure
        # entry point should agree, even for a very long malformed transcript.
        digits = text.lstrip("0") or "0"
        value = int(digits) if len(digits) <= len(str(limit)) else None
    else:
        value = NUMBER_WORDS.get(text.replace("-", " "))
    return value if value is not None and 1 <= value <= limit else None


def _rotation(direction: str, amount: str) -> Orbit | Unsupported:
    angle = _number(_DEGREE_SUFFIX.sub("", amount), MAX_ROTATION)
    if angle is None:
        return Unsupported(message=_ANGLE_RANGE)
    return Orbit(degrees=angle if direction == "right" else -angle)


_SAVE_VERB = re.compile(r"\b(?:add|archive|attach|bookmark|capture|document|file|include|keep|log|pin|preserve|put|"
                        r"record|register|remember|save|snapshot|stash|store)\b")
_OTHER_INTENT = re.compile(r"\b(?:find|highlight|jump|next|open|orbit|previous|restore|rotate|select|show|slices?|window)\b")
_NOTE_WORD = re.compile(r"\b(?:notes?|saying|entitled)\b")
_MALFORMED_NUMBER = re.compile(r"(?<!\w)[+−-]\s*(?:\d|[a-z])|\b(?:minus|negative|half|quarter)\b")


def _named_landmark(label: str, case: Case) -> str | None:
    # Case.landmark also handles context (and can supply a sole default). A bare
    # pronoun, or a malformed alias such as '-Alpha', is never a named selection.
    alias = normalize_landmark(label)
    if not alias or alias in _DEICTIC or _STRAY_HYPHEN.search(label):
        return None
    landmark = case.landmark(label, None)
    return landmark.id if landmark is not None else None


def landmark_prompt(case: Case, label: str | None = None) -> str:
    targets = case.manifest.landmarks
    if not targets:
        return "This case has no named targets."
    name = normalize_landmark(label) if label else ""
    if name and name not in _DEICTIC:
        # A partial name can narrow a question, never select a landmark. Prefer
        # display names/IDs (e.g. both kidneys) over incidental words in aliases.
        def mentions(text: str) -> bool:
            return f" {name} " in f" {normalize_landmark(text)} "

        targets = (tuple(item for item in targets if mentions(item.label) or mentions(item.id))
                   or tuple(item for item in targets if any(mentions(alias) for alias in item.aliases)))
    return " or ".join(item.label for item in targets) + "?" if targets else _TARGET


def parse_command(transcript: str, case: Case) -> SpokenAction:
    """Recognize one allowlisted action without I/O or consulting mutable session state."""
    if len(transcript) > 2000 or not transcript.strip() or "\x00" in transcript:
        return Unsupported(message=_HELP)
    try:
        instruction, note = split_note(transcript)
    except ValueError:
        return Clarify(message=_NOTE_HINT)
    # Unlike normalize(), leave hyphens intact: 'next -3 slices' is not +3.
    command = " ".join(instruction.casefold().strip().rstrip(".?!").split())
    if not command or _AMBIGUOUS.search(command):
        return Clarify(message=_SINGLE)

    if _CAPTURE.fullmatch(command):
        return Capture(note=note if note is not None else "")
    if _NOTE_WORD.search(command) or note is not None and (
        not _SAVE_VERB.search(command) or _OTHER_INTENT.search(command)
    ):
        return Clarify(message=_NOTE_HINT)

    if match := _SHOW.fullmatch(command):
        label = match[1]
        if label.removeprefix("the ") in _DEICTIC:
            return ShowLandmark(label="target")
        target = _named_landmark(label, case)
        return ShowLandmark(label=target) if target is not None else Clarify(message=landmark_prompt(case, label))
    if match := _STEP.fullmatch(command):
        count = _number(match[2] or "one", MAX_STEP)
        if count is None:
            return Unsupported(message=_STEP_RANGE)
        return StepSlices(offset=count if match[1] == "next" else -count)
    if match := _ROTATE_FIRST.fullmatch(command):
        return _rotation(match[1], match[2])
    if match := _ROTATE_LAST.fullmatch(command):
        return _rotation(match[2], match[1])
    if match := _WINDOW.fullmatch(command):
        preset = None if _STRAY_HYPHEN.search(match[1]) else case.preset(match[1])
        return ApplyWindow(label=preset.id) if preset else Clarify(message=_PRESET)
    if match := _OPEN.fullmatch(command):
        number = _number(match[1], MAX_REFERENCE)
        return OpenNumber(number=number) if number is not None else Unsupported(message=_ENTRY)

    # A broken form of a known instruction belongs to this parser, not the model.
    verb = command.split()[0]
    if verb in {"show", "find", "jump", "select"}:
        return Clarify(message=landmark_prompt(case))
    if _STEP_LEAD.match(command):
        return Unsupported(message=_STEP_RANGE)
    if verb == "rotate":
        return Unsupported(message=_ANGLE_RANGE)
    if verb == "use":
        return Clarify(message=_PRESET)
    if verb in {"open", "restore"}:
        return Unsupported(message=_ENTRY)
    if verb in {"save", "add"}:
        return Clarify(message=_NOTE_HINT)
    # PR1's browser also accepts a bare manifest landmark name.
    if (target := _named_landmark(command, case)) is not None:
        return ShowLandmark(label=target) if note is None else Clarify(message=_NOTE_HINT)
    if _MALFORMED_NUMBER.search(command):
        return Unsupported(message="Choose a positive whole number and a single direction.")
    return Unrecognized(message=_HELP)
