"""The Rule 1 gate for a film's text, shared by the writer, Copy and (later) export."""
from .errors import AppError
from .film import clean_film, clean_person
from .safety import check
from .safety.fixed import Passage
from .video.clips import shown_people

MAX_COPY = 200000


def people(characters):
    """Names and ages for the gate. A library character under 18 stays under 18 at any later age."""
    return [{"name": row["name"], "age": "under 18" if row.get("minor") else row["age"]}
            for row in characters]


def person_passages(person, label):
    return [Passage(label + " name", person["name"], False), Passage(label + " age", person["age"]),
            Passage(label + " look", person["look"]), Passage(label + " voice", person["voice"])]


def facts(film):
    """The text every request about a film carries: idea, synopsis, cast, places, objects, episodes."""
    found = [Passage("Title", film["title"]), Passage("Idea", film["idea"]),
             Passage("Visual style", film["style"]), Passage("Synopsis", film["synopsis"]),
             Passage("Music", film["music"])]
    for person in film["characters"]:
        found += person_passages(person, "Character " + (person["name"] or "without a name"))
    for kind, rows in (("Place", film["places"]), ("Object", film["objects"])):
        for row in rows:
            found += [Passage(kind + " name", row["name"], False), Passage(kind + " " + row["name"], row["look"])]
    for index, episode in enumerate(film["episodes"], 1):
        found += [Passage("Episode %d title" % index, episode["title"]),
                  Passage("Episode %d summary" % index, episode["summary"])]
    return _filled(found)


def clip_passages(clip, label):
    found = []
    for index, shot in enumerate([clip] + clip["cuts"], 1):
        where = label + (", shot %d" % index if clip["cuts"] else "")
        found.append(Passage(where, shot["what"]))
        if shot["line"]:
            found.append(Passage(where + ", dialogue", shot["line"]["text"]))
    return found + [Passage(label + ", how it ends", clip["end"])]


def scene_passages(scene, label):
    found = [Passage(label + " name", scene["name"]), Passage(label + " summary", scene["summary"]),
             Passage(label + " mood", scene["mood"]), Passage(label + ", who is where", scene["layout"])]
    for index, clip in enumerate(scene["clips"], 1):
        found += clip_passages(clip, "%s, clip %d" % (label, index))
    return _filled(found)


def _filled(passages):
    return [p for p in passages if p.text.strip()]


class Assistant:
    def __init__(self, settings, openrouter):
        self.settings = settings
        self.openrouter = openrouter

    def _ask(self, instructions, user_text):
        """Used by the gate's second check."""
        return self.openrouter.send_chat(
            self.settings.api_key(), self._check_model(), instructions,
            [{"role": "user", "content": user_text}], temperature=0)

    def _check_model(self):
        return self.settings.values()["check_model"]

    def gate(self, characters, subject, context=(), show_passages=True, pictured=None):
        """Return None when the text may pass, else what the page shows about the block."""
        verdict = check(subject, people(characters), context, self._ask, show_passages,
                        None if pictured is None else people(pictured))
        if verdict.allowed:
            return None
        return {"blocked": {"reason": verdict.reason, "step": verdict.step, "passages": verdict.passages,
                            "model": self._check_model() if verdict.step == "llm" else ""}}

    def copy(self, raw_film, text, raw_person=None, clip_id=None, also_shown=()):
        """Check text again before the page puts it on the clipboard. My characters have no film, so
        there the person is given instead. clip_id: the text is that clip's video prompt. also_shown: more
        {name, age} the text is judged with, which can only make the check stricter."""
        person = clean_person(raw_person) if isinstance(raw_person, dict) else None  # who the picture shows
        if raw_film is None and person:
            people_in_it, known = [person], _filled(person_passages(person, "Character"))
        else:
            film = clean_film(raw_film)
            people_in_it, known = film["characters"], facts(film)
        if not isinstance(text, str) or not text.strip():
            raise AppError("The text to copy is empty.")
        if len(text) > MAX_COPY:
            raise AppError("The text to copy is too long.")
        text = text.encode("utf-8", "replace").decode("utf-8")
        pictured = [person] if person else []
        if clip_id is not None:
            pictured = shown_people(film if raw_film is not None else {"characters": [], "scenes": []}, clip_id, text)
        extra = list(also_shown)
        return self.gate(people_in_it + extra, [Passage("Text to copy", text)], known,
                         pictured=pictured + extra) or {"text": text}
