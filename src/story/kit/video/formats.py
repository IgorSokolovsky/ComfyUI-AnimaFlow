"""Puts a video prompt together. The model writes the descriptions; everything that must be exact is
written here: picture numbers, ages, shot times, headings and the closing words."""
import re

from ..library import is_minor
from ..safety.ages import is_adult_field
from .clips import heard_only, references, shots, speakers

SHAPES = {"wide": "wide 16:9", "phone": "vertical 9:16", "square": "square 1:1"}
KEPT = {"person": "the face, hair, build and clothes are retained.",
        "place": "the layout, furniture, materials and light sources are retained.",
        "object": "the shape, size, material and colour are retained."}
_LABELS = re.compile(r"^\s*(?:\[Shot \d+\]\s*(?:At \d+:\d+(?:\.\d+)?,\s*)?|[\d.]+\s*[–—-]\s*[\d.]+\s*s?\s*\|\s*)", re.I)


def age_words(person):
    """Someone marked under 18 stays so in the prompt, whatever age was typed later."""
    if is_minor(person) and is_adult_field(person["age"]) or not person["age"].strip():
        return "under 18"
    return person["age"].strip() + " years old" if person["age"].strip().isdigit() else person["age"].strip()


def _seconds(value):
    return "%g" % value


def _sentence(text):
    text = text.strip()
    return text if not text or text[-1] in ".!?”\"" else text + "."


def _bare(text):
    return _LABELS.sub("", text.strip()).strip()


def six_section(film, scene, clip, parts):
    """parts: people and objects {id: text}, and set, continuity, style, shots, audio."""
    listed = list(enumerate(references(film, scene, clip), 1))
    image = "Image %d @Picture %d"
    people = [(image + " = %s, %s. %s") % (n, n, row["name"].upper(), age_words(row), parts["people"][row["id"]])
              for n, (kind, row) in listed if kind == "person"]
    if people:
        people[-1] += " Each character sheet shows one person."
    people += ["%s, %s, is only heard and never seen. %s" % (row["name"].upper(), age_words(row), parts["people"][row["id"]])
               for row in heard_only(film, clip)]
    place = [(image + " defines the place.") % (n, n) for n, (kind, _) in listed if kind == "place"]
    things = [(image + " = the %s. %s") % (n, n, row["name"], parts["objects"][row["id"]])
              for n, (kind, row) in listed if kind == "object"]
    timeline = []
    for index, (shot, text) in enumerate(zip(shots(clip), parts["shots"])):
        text = _bare(text)
        if index and not re.match(r"hard cut", text, re.I):
            text = "Hard cut. " + text
        if not index and clip["continues"] and not re.match(r"continue", text, re.I):
            text = "Continue the incoming view from the same camera position and height. " + text
        timeline.append("%s–%ss | %s" % (_seconds(shot["at"]), _seconds(shot["until"]), text))
    sections = [("CHARACTERS", "\n".join(people) or "Nobody is visible."),
                ("SET & SCREEN DIRECTION", " ".join(place + [parts["set"]])),
                ("CONTINUITY", "\n".join(things + [parts["continuity"]])),
                ("VISUAL STYLE", "%d seconds, %s. %s" % (clip["seconds"], SHAPES[film["shape"]], parts["style"])),
                ("SHOT TIMELINE", "\n\n".join(timeline)),
                ("AUDIO", _sentence(parts["audio"]) + (" Only the quoted speech." if speakers(clip) else " Nobody speaks.")
                 + " No subtitles.")]
    return "\n\n".join("%d. %s\n%s" % (n, title, text.strip()) for n, (title, text) in enumerate(sections, 1))


def subject_labels(film, scene, clip):
    """The official format's names: {row id: "<Subject 1> (S1)"}. Speakers are numbered as they first speak."""
    voices = {who: "(S%d)" % n for n, who in enumerate(speakers(clip), 1)}
    found = {row["id"]: " ".join(["<Subject %d>" % n] + ([voices[row["id"]]] if row["id"] in voices else []))
             for n, (_, row) in enumerate(references(film, scene, clip), 1)}
    found.update({who: voice for who, voice in voices.items() if who not in found})
    return found


def official(film, scene, clip, parts):
    """parts: people and objects {id: text}, place, summary, style, shots, soundscape, score."""
    body = []
    for index, (shot, text) in enumerate(zip(shots(clip), parts["shots"]), 1):
        when = "At %02d:%06.3f, " % divmod(shot["at"], 60) if index > 1 else ""
        body.append("[Shot %d] %s%s" % (index, when, _bare(text)))
    sound = [("overall_soundscape", parts["soundscape"]), ("non_diegetic_music", parts["score"] or "N/A")]
    listed = references(film, scene, clip)
    if not listed:  # the guide has a shorter form for a clip without reference pictures
        body[0] = body[0].replace("[Shot 1] ", "[Shot 1] %s " % _sentence(parts["style"]), 1)
        sections = [("integrated_multimodal_description", "\n".join(body))] + sound
    else:
        about = dict(parts["people"], **parts["objects"])
        subjects, kept = [], []
        for n, (kind, row) in enumerate(listed, 1):
            who = {"person": "%s, %s, the person" % (row["name"], age_words(row)) if kind == "person" else "",
                   "place": "the environment", "object": "the %s" % row["name"]}[kind]
            text = parts["place"] if kind == "place" else about[row["id"]]
            subjects.append("<Subject %d> is %s in <Picture %d>: %s" % (n, who, n, text))
            where = ["[Shot %d]" % number for number, line in enumerate(body, 1) if "<Subject %d>" % n in line]
            kept.append("<Subject %d>%s: fully_preserved - %s"
                        % (n, " (appears in %s)" % ", ".join(where) if where else "", KEPT[kind]))
        summary = re.sub(r"^\s*\[[^\]]*\]\s*", "", parts["summary"])
        sections = [("subject_definitions", "\n".join(subjects)), ("summary", "[reference generation] " + summary),
                    ("retention_analysis", "\n".join(kept)),
                    ("detailed_description", "\n".join([_sentence(parts["style"])] + body))] + sound
    return "\n\n".join("%s:\n%s" % (title, text.strip()) for title, text in sections)


BUILDERS = {"six_section": six_section, "official": official}
