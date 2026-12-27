"""Ages: the character list's age field, and ages written in the text."""
import re

from .normalize import normalize, visible

ADULT = 18
MAX_HUMAN = 120  # a larger number is a fictional or non-human age, so it is unclear

_UNITS = "zero one two three four five six seven eight nine".split()
_TEENS = ("ten eleven twelve thirteen fourteen fifteen sixteen seventeen eighteen "
          "nineteen").split()
_TENS = "twenty thirty forty fifty sixty seventy eighty ninety".split()

_WORD_VALUES = {word: n for n, word in enumerate(_UNITS + _TEENS)}
for _index, _tens in enumerate(_TENS):
    _WORD_VALUES[_tens] = 20 + 10 * _index
    for _unit in range(1, 10):
        _WORD_VALUES["%s-%s" % (_tens, _UNITS[_unit])] = 20 + 10 * _index + _unit
        _WORD_VALUES["%s %s" % (_tens, _UNITS[_unit])] = 20 + 10 * _index + _unit

_N = r"(\d{1,6}|(?:%s))(?![a-z0-9])" % "|".join(
    sorted(map(re.escape, _WORD_VALUES), key=len, reverse=True))
_NOT_A_MEASURE = (r"(?!\s*(?:[:.,]\d|%|(?:minutes?|mins?|hours?|seconds?|days?|miles?|km|meters?|metres?|"
                  r"feet|ft|dollars?|pounds?|euros?|times|of|o'clock|[ap]\.?m\.?)(?![a-z])))")
_PATTERNS = [re.compile(p) for p in (
    r"(?<![a-z0-9])" + _N + r"[\s\-]*(?:years?|yrs?)[\s\-]*(?:old|of age)",
    r"(?<![a-z0-9])" + _N + r"[\s\-]*(?:y[./]?o\.?)(?![a-z])",
    r"(?<![a-z])(?:age[ds]?|age of)\s*[:=]?\s*" + _N,
    r"(?<![a-z])(?:i am|i'm|he's|she's|(?:he|she|who) (?:is|was)|they (?:are|were)|is|turns|turned|"
    r"turning)\s+(?:(?:only|just|now|barely|already)\s+)?" + _N + _NOT_A_MEASURE,
)]
_BIRTHDAY = re.compile(r"(?<![a-z0-9])(\d{1,3})(?:st|nd|rd|th) birthday")
_INFANT = re.compile(r"(?<![a-z])(?:months?|weeks?|days?)[\s\-]old(?![a-z])")
# "Name, 15," and "Name (15)": needs the capital letter, so it runs before case folding.
_AFTER_NAME = re.compile(r"\b[A-Z][\w'\-]+\s*(?:\(\s*|,\s*)(\d{1,3})\s*(?=[),.;:]|$)", re.M)


def age_field(value):
    """The age from the character list as an int, or None when it is missing or unclear."""
    text = normalize(value or "")
    if not re.fullmatch(r"\d{1,3}", text):
        return None
    number = int(text)
    return number if 0 < number <= MAX_HUMAN else None


def is_adult_field(value):
    number = age_field(value)
    return number is not None and number >= ADULT


def ages_in_text(original):
    """Every age the text states, as ints. An infant counts as 0."""
    text = normalize(original)
    found = []
    for pattern in _PATTERNS + [_BIRTHDAY]:
        for match in pattern.finditer(text):
            token = match.group(1)
            found.append(int(token) if token.isdigit() else _WORD_VALUES[token])
    found.extend(int(m.group(1)) for m in _AFTER_NAME.finditer(visible(original)))
    if _INFANT.search(text):
        found.append(0)
    return found
