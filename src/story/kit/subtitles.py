"""Subtitle cues from the script, as .srt text and as pictures to draw into the video."""
import os
import textwrap
import unicodedata

from .video.clips import shots

WIDTH, ROWS = 42, 2
_FONTS = (
    "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf", "/usr/share/fonts/dejavu/DejaVuSans.ttf",
    "/usr/share/fonts/truetype/liberation/LiberationSans-Regular.ttf",
    "/usr/share/fonts/truetype/liberation2/LiberationSans-Regular.ttf",
    "/usr/share/fonts/truetype/noto/NotoSans-Regular.ttf", "/usr/share/fonts/opentype/noto/NotoSans-Regular.ttf",
    "/Library/Fonts/Arial.ttf", "/System/Library/Fonts/Supplemental/Arial.ttf", "C:\\Windows\\Fonts\\arial.ttf",
)


def clip_cues(clip, seconds, carries):
    """[(from, to, rows)] in the clip's own time. seconds is the real length of its take."""
    found, listed = [], shots(clip)
    for index, shot in enumerate(listed):
        line = " ".join(shot["line"]["text"].split()) if shot["line"] else ""
        if not line or shot["at"] >= seconds:
            continue
        until = seconds if index == len(listed) - 1 else min(shot["until"], seconds)
        start, end = shot["at"] + .2, until - .1
        if index == 0 and carries and end - 2 >= 1:  # the first two seconds hold the incoming view
            start = 2.0
        if end <= start:
            start, end = shot["at"], until
        rows = textwrap.wrap(line, WIDTH)
        parts = [rows[n:n + ROWS] for n in range(0, len(rows), ROWS)]
        total = sum(len(" ".join(part)) for part in parts)
        at = start
        for part in parts:
            to = at + (end - start) * len(" ".join(part)) / total
            found.append((round(at, 3), round(to, 3), part))
            at = to
    return found


def _stamp(seconds):
    total = int(round(seconds * 1000))
    return "%02d:%02d:%02d,%03d" % (total // 3600000, total // 60000 % 60, total // 1000 % 60, total % 1000)


def srt(cues):
    return "".join("%d\n%s --> %s\n%s\n\n" % (number, _stamp(start), _stamp(end), "\n".join(rows))
                   for number, (start, end, rows) in enumerate(cues, 1))


def _font(size):
    from PIL import ImageFont

    for path in _FONTS:
        if os.path.isfile(path):
            return ImageFont.truetype(path, size)
    try:
        return ImageFont.load_default(size)
    except TypeError:  # an old Pillow has one size only
        return ImageFont.load_default()


def missing_letters(text):
    """Letters the font draws as its "unknown letter" box."""
    font = _font(32)

    def shape(letter):
        mask = font.getmask(letter)
        return mask.size, bytes(mask)

    unknown = shape("\U000ffffe")
    return [letter for letter in sorted(set(text))
            if not letter.isspace() and unicodedata.category(letter)[0] != "C" and shape(letter) == unknown]


def right_to_left_broken(text):
    """Whether this text would be drawn in the wrong order, for lack of the shaping library."""
    from PIL import features

    return any(unicodedata.bidirectional(c) in ("R", "AL") for c in text) and not features.check("raqm")


def draw(rows, height, width, path):
    """One cue as a transparent PNG: white with a dark outline."""
    from PIL import Image, ImageDraw

    text, size = "\n".join(rows), max(12, int(round(height * .05)))
    while True:
        font, edge = _font(size), size // 12 + 1
        box = ImageDraw.Draw(Image.new("RGBA", (1, 1))).multiline_textbbox(
            (0, 0), text, font=font, stroke_width=edge, align="center")
        if box[2] - box[0] <= width * .94 or size <= 8:
            break
        size -= 2
    left, top, right, bottom = [int(v) for v in box]
    picture = Image.new("RGBA", (right - left + 2, bottom - top + 2), (0, 0, 0, 0))
    ImageDraw.Draw(picture).multiline_text((1 - left, 1 - top), text, font=font, fill=(255, 255, 255, 255),
                                           stroke_width=edge, stroke_fill=(16, 16, 16, 255), align="center")
    picture.save(path, "PNG")
