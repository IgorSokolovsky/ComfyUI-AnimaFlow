"""The writer's step for one clip's video prompt."""
from ..assistant import clip_passages, person_passages
from ..film import MAX_VIDEO_PROMPT, text
from ..safety.fixed import Passage
from ..video.checks import prompt_notes
from ..video.clips import basis, find_clip, heard_only, references, shots, shown_people, starts_from
from ..video.formats import BUILDERS, age_words, subject_labels
from . import prompts, replies
from .replies import BadReply
from .video_prompts import INSTRUCTIONS

MAX_REQUEST = 20000
_TEXTS = {"six_section": ("set", "continuity", "style", "audio"), "official": ("summary", "style", "soundscape")}


def _about(value, rows, label):
    """{id: text} for the people or objects, matched by name."""
    listed = [] if value is None else replies.items(value, label, 0, 100)
    found = {}
    for row in rows:
        entry = next((item for item in listed if isinstance(item.get("name"), str)
                      and replies.same(item["name"]) == replies.same(row["name"])), None)
        if entry is None:
            raise BadReply("The list of %s must have an entry for each one, with the same name." % label)
        found[row["id"]] = replies.words(entry.get("text"), "The text about each of the %s" % label, 3000)
    return found


def _read(value, form, clip, people, objects, place):
    count, listed = len(shots(clip)), value.get("shots")
    if not isinstance(listed, list) or len(listed) != count:
        raise BadReply("\"shots\" must have exactly %d text%s, one for each shot." % (count, "" if count == 1 else "s"))
    parts = {name: replies.words(value.get(name), "\"%s\"" % name, 6000) for name in _TEXTS[form]}
    parts.update(people=_about(value.get("people"), people, "people"),
                 objects=_about(value.get("objects"), objects, "objects"),
                 shots=[replies.words(shot, "The text of each shot", 6000) for shot in listed])
    if form == "official":
        parts["place"] = replies.words(value.get("place"), "\"place\"", 3000, needed=bool(place))
        parts["score"] = replies.words(value.get("score"), "\"score\"", 3000, needed=False)
    return parts


def video(writer, film, args):
    scene, index = find_clip(film, args.get("id"))
    clip, form = scene["clips"][index], writer.settings.values()["prompt_format"]
    listed = references(film, scene, clip)
    unseen = heard_only(film, clip)
    people = [row for kind, row in listed if kind == "person"] + unseen
    objects = [row for kind, row in listed if kind == "object"]
    place = next((row for kind, row in listed if kind == "place"), None)
    labels = subject_labels(film, scene, clip) if form == "official" else {}
    names = {row["id"]: row["name"] for row in film["characters"]}

    def described(row, **more):
        label = {"label": labels[row["id"]]} if row["id"] in labels else {}
        return dict({"name": row["name"], "look": row["look"]}, **more, **label)

    data = {
        "visual_style": film["style"], "music": film["music"], "kind_of_film": film["type"].replace("_", " "),
        "scene": {"summary": scene["summary"], "light": scene["light"], "mood": scene["mood"], "layout": scene["layout"],
                  "place": described(place) if place else ""},
        "people": [described(row, age=age_words(row), voice=row["voice"], **({"only_heard": True} if row in unseen else {}))
                   for row in people],
        "objects": [described(row) for row in objects],
        "clip": {"seconds": clip["seconds"], "carries_on": clip["continues"], "starts_from": starts_from(scene, index),
                 "ends_on": clip["end"], "shots": [
                     {"shot": n, "seconds": round(shot["until"] - shot["at"], 1), "what": shot["what"],
                      "framing": shot["framing"], "camera": shot["camera"],
                      "speaker": names.get(shot["line"]["who"], "an unknown voice") if shot["line"] else "",
                      "line": shot["line"]["text"] if shot["line"] else ""} for n, shot in enumerate(shots(clip), 1)]},
        "clip_after": scene["clips"][index + 1]["what"] if index + 1 < len(scene["clips"]) else ""}
    sent = [Passage("Visual style", film["style"]), Passage("Music", film["music"]),
            Passage("Scene summary", scene["summary"]), Passage("Scene mood", scene["mood"]),
            Passage("Who is where", scene["layout"]), Passage("How the clip before ends", data["clip"]["starts_from"]),
            Passage("The clip after", data["clip_after"])] + clip_passages(clip, "Clip")
    for row in people:
        sent += person_passages(row, "Character " + row["name"])
    for row in objects + ([place] if place else []):
        sent += [Passage("Name", row["name"], False), Passage(row["name"], row["look"])]
    current = text(args.get("current"), "The video prompt", MAX_VIDEO_PROMPT)
    wish = text(args.get("request"), "Your request", MAX_REQUEST)
    task = "Write the prompt."
    if current:
        data["current_prompt"] = current
        sent.append(Passage("Video prompt", current))
    if wish.strip():
        task = "Write the prompt again, changed as the user asks. The user's request: " + wish
        sent.append(Passage("Your request", wish))

    def read(value):
        parts = _read(value, form, clip, people, objects, place)
        # What the user has already decided stays. Only empty notes are filled in.
        notes = {name: kept.strip() and kept or replies.words(value.get(name), "\"%s\"" % name, limit)
                 for name, kept, limit in (("end", clip["end"], 4000), ("layout", scene["layout"], 4000),
                                           ("music", film["music"], 2000))}
        result = BUILDERS[form](film, scene, clip, parts)
        if len(result) > MAX_VIDEO_PROMPT:
            raise BadReply("It is much too long.")
        filled = dict(scene, layout=notes["layout"], clips=[dict(row, end=notes["end"]) if row is clip else row
                                                            for row in scene["clips"]])
        done = dict(notes, prompt={"text": result, "format": form, "refs": [row["id"] for _, row in listed],
                                   "basis": basis(dict(film, music=notes["music"]), filled, index)})
        problems = prompt_notes(film, scene, clip, result, form)
        if problems:  # asked for once more; if it stays, the page shows the warning
            raise BadReply(" ".join(problems), done)
        return done

    return writer.run(
        film["characters"], [p for p in sent if p.text.strip()], INSTRUCTIONS[form], prompts.request(task, **data), read,
        lambda result: (film["characters"], [Passage("Video prompt", result["prompt"]["text"]),
                                             Passage("How the clip ends", result["end"]),
                                             Passage("Who is where", result["layout"]), Passage("Music", result["music"])]),
        model=writer.settings.values()["prompt_model"], pictured=shown_people(film, clip["id"], current + " " + wish))
