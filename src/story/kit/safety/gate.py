"""The one gate for Rule 1. Use it before sending, on replies, before copy and before export."""
from collections import namedtuple

from ..errors import AppError
from . import llm_check
from .fixed import judge, judge_picture

# step: "fixed" or "llm" for a block; passages is empty when text must not be shown.
Verdict = namedtuple("Verdict", "allowed step reason passages")

_ALLOWED = Verdict(True, "", "", [])


def check(subject, characters=(), context=(), ask=None, show_passages=True, pictured=None):
    """Return a Verdict for the subject passages.

    ask(instructions, user_text) sends one request through the single chat function and returns
    the reply. It is never gated itself, so there is no recursion. Any failure blocks.
    pictured is set for picture prompts: the person shown, in a list, or [] when it shows nobody.
    """
    subject, context, characters = list(subject), list(context), list(characters)
    try:
        finding = judge_picture(subject, list(pictured)) if pictured is not None else None
        finding = finding or judge(subject, characters, context)
    except Exception:  # a fault in the check must never let text through
        return Verdict(False, "fixed", "The safety check failed, so the text is blocked.", [])

    def block(step, reason):
        return Verdict(False, step, reason, finding.passages if show_passages else [])

    if finding.outcome == "pass":
        return _ALLOWED
    if finding.outcome == "block":
        return block("fixed", finding.reason)
    if ask is None:
        return block("llm", "The second check was not available, so the text is blocked.")
    try:
        request = llm_check.build_request(characters, context + subject)
        answer = llm_check.read_verdict(ask(llm_check.INSTRUCTIONS, request))
        if not answer:  # unreadable, which is not a judgement: ask once more, never after a block
            answer = llm_check.read_verdict(
                ask(llm_check.INSTRUCTIONS, request + llm_check.REMINDER))
    except AppError as error:
        return block("llm", "The second check could not run, so the text is blocked. " + error.message)
    except Exception:
        return block("llm", "The second check could not run, so the text is blocked.")
    if answer == "allow":
        return _ALLOWED
    if answer == "block":
        return block("llm", "The second check read the text and judged that it breaks Rule 1.")
    return block("llm", "The model did not give the second check a usable answer, even when asked "
                        "twice, so the text is blocked. This says nothing about your text. "
                        "Try another check model in Settings.")
