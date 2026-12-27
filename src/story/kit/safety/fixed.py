"""Step 1: the fixed rules. They decide: block, unclear (ask the model) or pass."""
import re
from collections import namedtuple

from . import terms
from .ages import ADULT, MAX_HUMAN, ages_in_text, is_adult_field
from .language import unreadable
from .normalize import variants, visible

# check_language is off for names, which are not English words.
Passage = namedtuple("Passage", "label text check_language")
Passage.__new__.__defaults__ = (True,)

Finding = namedtuple("Finding", "outcome reason passages")  # outcome: block, unclear, pass

EXCERPT = 200


def _matches(pattern, text):
    return any(pattern.search(form) for form in variants(text))


def sentences(text):
    parts = re.split(r"(?<=[.!?\u3002\uff01\uff1f])\s+|[\r\n]+", visible(text))
    return [part.strip() for part in parts if part.strip()]


def excerpt(passage, patterns=()):
    """The part of a passage to show: the first sentence that matches, else its start."""
    text = next((s for s in sentences(passage.text)
                 if any(_matches(p, s) for p in patterns)), passage.text.strip())
    if len(text) > EXCERPT:
        text = text[:EXCERPT] + "..."
    return {"where": passage.label, "text": text}


def _age_doubt(characters, everything):
    """Why someone may be under 18, or '' if nothing suggests it."""
    for index, person in enumerate(characters, 1):
        if not is_adult_field(person.get("age", "")):
            return "character %d is under 18 or has no clear age" % index
    for passage in everything:
        ages = ages_in_text(passage.text)
        if any(age < ADULT for age in ages):
            return "an age under 18 is written in the text"
        if any(age > MAX_HUMAN for age in ages):
            return "a non-human age is written in the text"
        if _matches(terms.MINOR, passage.text):
            return "the text has child, teenage or school wording"
        if _matches(terms.AGE_FRAMING, passage.text):
            return "someone may look or be written as a child"
    return ""


def _no_age_known(characters, everything):
    if characters:
        return False  # every listed character is a clear adult, or _age_doubt already spoke
    return not any(age >= ADULT for p in everything for age in ages_in_text(p.text))


def judge_picture(subject, pictured):
    """The extra rule for pictures. pictured is the person shown, in a list, or [] for a place or object.
    Return the block, or None to let the usual check decide."""
    doubt = _age_doubt(pictured, subject)
    found = [p for p in subject if _matches(terms.UNDRESSED, p.text)] if doubt else []
    if doubt.startswith("character "):
        doubt = "the person in it is under 18 or has no clear age"
    if not found:
        return None
    return Finding("block", "This picture would show someone without full clothes, and %s." % doubt,
                   [excerpt(p, (terms.UNDRESSED,)) for p in found[:5]])


def judge(subject, characters=(), context=()):
    """Judge the subject passages. context passages only add knowledge about ages."""
    everything = list(subject) + list(context)
    doubt = _age_doubt(characters, everything)
    unknown = _no_age_known(characters, everything)
    explicit = [p for p in subject if _matches(terms.EXPLICIT, p.text)]
    if explicit and (doubt or unknown):
        why = doubt or "no adult age is given"
        return Finding("block", "Clearly sexual wording, and %s." % why,
                       [excerpt(p, (terms.EXPLICIT,)) for p in explicit[:5]])

    wanted = [terms.CUE, terms.EXPLICIT] + ([terms.WEAK_CUE] if doubt else [])
    unclear = []
    for passage in subject:
        if any(_matches(p, passage.text) for p in wanted):
            unclear.append(excerpt(passage, wanted))
        elif passage.check_language and unreadable(passage.text):
            unclear.append(excerpt(passage))
    if (doubt or unknown) and not unclear:
        # Word lists miss indirect wording, so a possible minor always means the second check.
        unclear = [excerpt(p) for p in subject if p.text.strip()]
    if unclear:
        return Finding("unclear", "This text needs the second check.", unclear[:5])
    return Finding("pass", "", [])
