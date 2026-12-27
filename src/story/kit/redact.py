"""Keep API keys out of anything that is shown or logged."""
import re

_KEY_SHAPE = re.compile(r"sk-or-[A-Za-z0-9_\-]{8,}")


def redact(text, key=""):
    text = str(text)
    if key:
        text = text.replace(key, "[key removed]")
    return _KEY_SHAPE.sub("[key removed]", text)
