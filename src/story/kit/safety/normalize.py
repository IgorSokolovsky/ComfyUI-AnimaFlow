"""Make text comparable before matching: NFKC, case, invisible characters, spacing."""
import re
import unicodedata

_SPACED = re.compile(r"(?<![^\W_])(?:[^\W\d_][ .\-_*|]){2,}[^\W\d_](?![^\W_])")
_LEET = str.maketrans("013457@$!", "oieastasi")
_LEET_WORD = re.compile(r"(?<!\S)(?=\S*[a-z])(?=\S*[013457@$!])[a-z013457@$!]*[a-z][a-z013457@$!]*")


def visible(text):
    """NFKC, without zero-width and other invisible format characters. Case is kept."""
    text = unicodedata.normalize("NFKC", text)
    text = "".join(ch for ch in text if unicodedata.category(ch) != "Cf")
    return text.replace("\u2019", "'").replace("\u2018", "'")


def normalize(text):
    text = visible(text).casefold()
    text = "".join(ch for ch in unicodedata.normalize("NFKD", text)
                   if unicodedata.category(ch) != "Mn")
    text = _SPACED.sub(lambda m: re.sub(r"[ .\-_*|]", "", m.group()), text)
    return re.sub(r"\s+", " ", text).strip()


def variants(text):
    """The normal form, plus one with digits and symbols inside words read as letters."""
    plain = normalize(text)
    decoded = _LEET_WORD.sub(lambda m: m.group().rstrip("!").translate(_LEET), plain)
    return (plain,) if decoded == plain else (plain, decoded)
