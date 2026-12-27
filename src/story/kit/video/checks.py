"""What to look at in a clip and its video prompt. These are warnings; only Rule 1 blocks."""
import re

from .clips import MAX_REFERENCES, basis, references, shots

WORDS_PER_SECOND = 2.5
HOLD = 2  # seconds a clip that carries on from the last one needs before a cut or speech
_PICTURE = re.compile(r"(?:@Picture |<Picture |(?<!\w)Image )(\d{1,3})")
_TIME = re.compile(r"^\s*(\d+(?:\.\d+)?)\s*[–—-]\s*(\d+(?:\.\d+)?)\s*s\s*\|", re.M)
_CUT = re.compile(r"^\s*\[Shot (\d+)\](?:\s*At (\d+):(\d+(?:\.\d+)?))?", re.M)


def words(text):
    return re.findall(r"[^\W_]+", re.sub(r"['’]", "", text.casefold()))


def _pictures(text, count):
    named = {int(number) for number in _PICTURE.findall(text)}
    unknown, missing = sorted(n for n in named if not 1 <= n <= count), [n for n in range(1, count + 1) if n not in named]
    found = []
    if unknown:
        found.append("Wrong picture number: the prompt names picture %s, and this clip has %d."
                     % (", ".join(map(str, unknown)), count))
    if missing:
        found.append("The prompt never names picture %s." % ", ".join(map(str, missing)))
    return found


def _timeline(text, clip, official):
    wanted = [(shot["at"], shot["until"]) for shot in shots(clip)]
    if official:
        body = text.split("detailed_description:")[-1].split("integrated_multimodal_description:")[-1].split("overall_soundscape:")[0]
        marks = _CUT.findall(body)
        starts = [int(minutes or 0) * 60 + float(seconds or 0) for _, minutes, seconds in marks]
        if [int(number) for number, _, _ in marks] != list(range(1, len(wanted) + 1)):
            return ["The prompt should have %d shot%s, numbered in order." % (len(wanted), "" if len(wanted) == 1 else "s")]
        return [] if all(abs(a - b[0]) < .06 for a, b in zip(starts, wanted)) else ["The shot times in the prompt differ from the clip."]
    times = [(float(a), float(b)) for a, b in _TIME.findall(text)]
    if not times:
        return ["The prompt has no shot times, such as “0–4s |”."]
    found = []
    for (_, end), (start, _) in zip(times, times[1:]):
        if abs(start - end) >= .06:
            found.append("The shots %s between %g and %g seconds." % (
                "leave a gap" if start > end else "overlap", min(start, end), max(start, end)))
    if times[0][0] != 0 or abs(times[-1][1] - clip["seconds"]) >= .06:
        found.append("The shots in the prompt run from %g to %g seconds, and the clip lasts %d." % (
            times[0][0], times[-1][1], clip["seconds"]))
    return found


def _speech(text, clip, official):
    """Every line must be there word for word, and nobody may say anything else."""
    if not official:
        part = re.search(r"SHOT TIMELINE(.*?)(?:^\s*6\. AUDIO|\Z)", text, re.S | re.M)
        text = part.group(1) if part else text
    quotes = re.findall(r"<d>(?:\s*\[[^\]]*\])?(.*?)</d>" if official else r"“([^”]*)”|\"([^\"]*)\"", text, re.S)
    quotes = [words("".join(quote)) for quote in quotes]
    lines = [words(shot["line"]["text"]) for shot in shots(clip) if shot["line"]]
    said, spoken = iter([word for quote in quotes for word in quote]), [word for line in lines for word in line]
    found = []
    if not all(word in said for word in spoken):  # "in" moves the iterator on, so the order counts
        found.append("Some of the dialogue is missing from the prompt, or is not word for word.")
    whole = " %s " % " ".join(spoken)
    if any(" %s " % " ".join(quote) not in whole for quote in quotes if quote):
        found.append("The prompt has speech in quotation marks that is not in the clip's dialogue.")
    return found


def prompt_notes(film, scene, clip, text, form):
    """Problems in the text itself."""
    official, count = form == "official", len(references(film, scene, clip))
    return _pictures(text, count) + _timeline(text, clip, official) + _speech(text, clip, official)


def clip_notes(film, scene, clip):
    """Problems with the plan, with or without a prompt: [(about, text)]."""
    found, count = [], len(references(film, scene, clip))
    if count > MAX_REFERENCES:
        found.append(("pictures", "This clip uses %d pictures, and %d is the most. Show fewer people or objects."
                      % (count, MAX_REFERENCES)))
    every = shots(clip)
    for index, shot in enumerate(every, 1):
        said, room = len(words(shot["line"]["text"])) if shot["line"] else 0, shot["until"] - shot["at"]
        where = "Shot %d" % index if len(every) > 1 else "The dialogue"
        if said > round(room * WORDS_PER_SECOND):
            found.append(("dialogue", "%s has %d words, and about %d fit in %g seconds."
                          % (where, said, round(room * WORDS_PER_SECOND), round(room, 1))))
        elif index == 1 and clip["continues"] and said and room - said / WORDS_PER_SECOND < HOLD - .25:
            found.append(("carry", "This clip carries on from the last one, so speech should start after about "
                          "2 seconds. There is not enough time for that."))
        if len(every) > 1 and room < 1:
            found.append(("shots", "Shot %d lasts less than a second." % index))
    if clip["continues"] and len(every) > 1 and every[1]["at"] < HOLD:
        found.append(("carry", "This clip carries on from the last one, so the first cut should come after about 2 seconds."))
    return found


def review(film):
    """{clip id: {basis, notes}} for the page. notes: [{about, text}]."""
    found = {}
    for scene in film["scenes"]:
        for index, clip in enumerate(scene["clips"]):
            now, prompt = basis(film, scene, index), clip["prompt"]
            notes = clip_notes(film, scene, clip)
            if prompt["text"].strip():
                if prompt["refs"] != [row["id"] for _, row in references(film, scene, clip)]:
                    notes.append(("numbers", "The people, the place or the objects changed, so the picture numbers in the "
                                  "prompt are wrong. Write it again."))
                elif prompt["basis"] != now:
                    notes.append(("changed", "The clip changed after this prompt was written."))
                notes += [("prompt", text) for text in prompt_notes(film, scene, clip, prompt["text"], prompt["format"])]
            found[clip["id"]] = {"basis": now, "notes": [{"about": about, "text": text} for about, text in notes]}
    return found
