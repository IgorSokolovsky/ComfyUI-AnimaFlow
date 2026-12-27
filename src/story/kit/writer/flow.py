"""The writer's steps. Each one: check what is sent, ask, read strictly, check the reply, return it.

The page sends the film and merges the result, so a step can be repeated or continued at any time.
"""
import math
import re

from ..assistant import facts, person_passages, scene_passages
from ..errors import AppError
from ..film import MAX_CAST, MAX_PROMPT, PROMPTS, clean_film, clean_person, text
from ..library import is_minor
from ..safety.ages import is_adult_field
from ..safety.fixed import Passage, excerpt
from . import prompts, replies
from .replies import BadReply
from .video import video

EPISODE_MINUTES = 10
MAX_REQUEST = 20000
_TYPES = {"short_drama": "short drama", "music_video": "music video", "anime": "anime"}


def episode_count(minutes):
    return max(1, int(math.ceil(minutes / float(EPISODE_MINUTES))))


def _people(film):
    return [{"name": p["name"], "age": p["age"], "look": p["look"], "voice": p["voice"]}
            for p in film["characters"]]


def _things(rows):
    return [{"name": row["name"], "look": row["look"]} for row in rows]


def _basics(film):
    return {"title": film["title"], "kind": _TYPES[film["type"]], "visual_style": film["style"],
            "synopsis": film["synopsis"] or film["idea"], "music": film["music"], "characters": _people(film),
            "places": _things(film["places"]), "objects": _things(film["objects"])}


class Writer:
    def __init__(self, settings, openrouter, assistant):
        self.settings = settings
        self.openrouter = openrouter
        self.assistant = assistant

    def run(self, characters, sent, instructions, request, read, passages, model=None, pictured=None):
        """sent: every passage in the request. read(object) returns the result, or raises BadReply.
        passages(result) returns (the characters after this step, the reply's passages)."""
        blocked = self.assistant.gate(characters, sent, pictured=pictured)
        if blocked:
            shown, wish = blocked["blocked"]["passages"], sent[-1]
            if wish.label.startswith("Your ") and all(row["where"] != wish.label for row in shown):
                # The check judges everything together, so what was just typed belongs in the list.
                shown.insert(0, excerpt(wish))
            return blocked
        model, problem = model or self.settings.values()["story_model"], ""
        for last in (False, True):
            answer = self.openrouter.send_chat(
                self.settings.api_key(), model, instructions,
                [{"role": "user", "content": request + (prompts.AGAIN % problem if problem else "")}])
            try:
                result = read(replies.read_object(answer))
                break
            except BadReply as error:
                if last and error.usable:
                    result = error.usable
                    break
                problem = str(error)
        else:
            raise AppError("The writer's reply could not be used, even when asked twice. %s Try again, or "
                           "choose another model in Settings." % problem, 502, "bad_reply")
        after, subject = passages(result)
        blocked = self.assistant.gate(after, subject, sent, show_passages=False, pictured=pictured)
        if blocked:
            blocked["blocked"]["reason"] = ("The writer's reply was blocked and is not shown. "
                                            + blocked["blocked"]["reason"])
            return blocked
        return result

    # ---- the steps ----

    def outline(self, film, args):
        """Title, synopsis, the missing part of the cast, places, objects and episodes."""
        if not film["idea"].strip():
            raise AppError("Write one or two sentences about the film first.")
        chosen, wanted = film["characters"], film["cast_size"]
        if any(not person["name"].strip() for person in chosen):
            raise AppError("Give every character a name first.")
        missing = max(0, wanted - len(chosen)) if wanted else 0
        low, high = (missing, missing) if wanted else (0 if chosen else 1, max(1, MAX_CAST - len(chosen)))
        episodes = episode_count(film["minutes"])
        cast = ("Create exactly %d new characters." % missing if wanted else
                "Create as many new characters as the story needs, at most %d." % high)
        request = prompts.request(
            "Write the outline of a %s of %d minutes in exactly %d episode%s.\n%s\nUse %d to %d places." % (
                _TYPES[film["type"]], film["minutes"], episodes, "" if episodes == 1 else "s", cast,
                min(2, film["minutes"]), 4 + 2 * episodes),
            idea=film["idea"], title=film["title"], visual_style=film["style"], chosen_characters=_people(film))

        def read(value):
            taken = {replies.same(person["name"]) for person in chosen}
            people = [dict(replies.read_person(row, taken), source="")
                      for row in replies.items(value.get("characters", []), "new characters", low, high)]
            return {"title": film["title"].strip() or replies.words(value.get("title"), "The title", 200),
                    "synopsis": replies.words(value.get("synopsis"), "The synopsis", 20000),
                    "music": film["music"].strip() or replies.words(value.get("music"), "The music", 2000, needed=False),
                    "characters": chosen + [dict(p, id=replies.new_id()) for p in people],
                    "places": replies.read_things(value.get("places"), "places", 1, 60),
                    "objects": replies.read_things(value.get("objects", []), "objects", 0, 60),
                    "episodes": [{"id": replies.new_id(),
                                  "title": replies.words(row.get("title"), "An episode's title", 200),
                                  "summary": replies.words(row.get("summary"), "An episode's summary", 8000)}
                                 for row in replies.items(value.get("episodes"), "episodes", episodes, episodes)]}

        return self.run(chosen, facts(film), prompts.OUTLINE, request, read,
                          lambda result: (result["characters"], facts(dict(film, **result))))

    def scenes(self, film, args):
        episode = replies.pick(film["episodes"], args.get("episode"), "episode")
        index = film["episodes"].index(episode)
        total = max(8, int(round(film["minutes"] * 60.0 / len(film["episodes"]))))
        request = prompts.request(
            "Write the scenes of episode %d. It lasts %d seconds, so use about %d scenes." % (
                index + 1, total, max(1, int(round(total / 40.0)))),
            film=_basics(film), episodes_before=[{"title": e["title"], "summary": e["summary"]}
                                                 for e in film["episodes"][:index]],
            episode={"number": index + 1, "title": episode["title"], "summary": episode["summary"]})
        return self.run(
            film["characters"], facts(film), prompts.SCENES, request,
            lambda value: {"scenes": replies.read_scenes(value.get("scenes"), film, episode["id"], total)},
            lambda result: (film["characters"], [p for n, scene in enumerate(result["scenes"], 1)
                                                 for p in scene_passages(scene, "Scene %d" % n)]))

    def clips(self, film, args):
        scene = replies.pick(film["scenes"], args.get("scene"), "scene")
        index = film["scenes"].index(scene)
        near = {"scene_before": film["scenes"][index - 1]["summary"] if index else "",
                "scene_after": film["scenes"][index + 1]["summary"] if index + 1 < len(film["scenes"]) else ""}
        request = prompts.request(
            "Write the clips of this scene. It lasts %d seconds, so use about %d clips." % (
                scene["seconds"], max(1, int(round(scene["seconds"] / 9.0)))),
            film=_basics(film), scene=self._scene(film, scene), **near)
        sent = (facts(film) + scene_passages(scene, "Scene")
                + [Passage(label.replace("_", " "), value) for label, value in near.items() if value])
        return self.run(
            film["characters"], sent, prompts.CLIPS, request,
            lambda value: {"clips": replies.read_clips(value.get("clips"), film, scene["seconds"]),
                           "layout": scene["layout"].strip()
                           or replies.words(value.get("layout"), "Who is where", 4000, needed=False)},
            lambda result: (film["characters"], scene_passages(dict(scene, **result), "Scene")))

    def change(self, film, args):
        """A change in the user's own words, to a clip and its scene, or to one character or place."""
        wish = text(args.get("request"), "Your request", MAX_REQUEST)
        if not wish.strip():
            raise AppError("Write what should change first.")
        kind = args.get("kind")
        if kind == "clip":
            return self._change_scene(film, args, wish)
        if kind in ("characters", "places", "objects"):
            return self._change_item(film, kind, replies.pick(film[kind], args.get("id"), "item"), wish)
        raise AppError("Choose what to change first.")

    def _change_scene(self, film, args, wish):
        scene = next((s for s in film["scenes"] if any(c["id"] == args.get("id") for c in s["clips"])), None)
        if scene is None:
            raise AppError("That clip is no longer in the film.", 409, "gone")
        request = prompts.request("The user's request: " + wish, film=_basics(film),
                                  scene=self._scene(film, scene, args["id"]))
        sent = facts(film) + scene_passages(scene, "Scene") + [Passage("Your request", wish)]

        def read(value):
            return {"say": replies.words(value.get("say"), "The short answer", 1000),
                    "scene": replies.read_changed_scene(value.get("scene"), film, scene)}

        return self.run(film["characters"], sent, prompts.CHANGE_SCENE, request, read,
                          lambda result: (film["characters"], scene_passages(result["scene"], "Scene")
                                          + [Passage("Answer", result["say"])]))

    def _change_item(self, film, kind, item, wish):
        person = kind == "characters"
        fields = ("name", "age", "look", "voice") if person else ("name", "look")
        request = prompts.request("The user's request: " + wish, film=_basics(film),
                                  change_this={name: item[name] for name in fields})
        others = {replies.same(row["name"]) for row in film[kind] if row is not item}

        def read(value):
            row = value.get("item")
            if not isinstance(row, dict):
                raise BadReply("The changed item is missing.")
            if person:
                # Someone under 18 stays marked, so a requested older age cannot lift Rule 1.
                changed = dict(replies.read_person(row, others), minor=is_minor(item))
            else:
                changed = {"name": replies.words(row.get("name"), "The name", 100),
                           "look": replies.words(row.get("look"), "The look", 4000)}
            return {"say": replies.words(value.get("say"), "The short answer", 1000),
                    "kind": kind, "item": dict(item, **changed)}

        def passages(result):
            rows = [result["item"] if row is item else row for row in film[kind]]
            found = (person_passages(result["item"], "Character") if person else
                     [Passage("Name", result["item"]["name"], False), Passage("Look", result["item"]["look"])])
            return rows if person else film["characters"], found + [Passage("Answer", result["say"])]

        return self.run(film["characters"], facts(film) + [Passage("Your request", wish)],
                          prompts.CHANGE_ITEM, request, read, passages)

    def person(self, film, args):
        """One new character from a description, for this film or (film is None) for the library."""
        wish = text(args.get("request"), "The description", MAX_REQUEST)
        if not wish.strip():
            raise AppError("Describe the person first.")
        chosen = film["characters"] if film else []
        taken = {replies.same(p["name"]) for p in chosen}
        data = {"film": _basics(film)} if film else {}
        request = prompts.request("Create this person: " + wish, **data)
        sent = (facts(film) if film else []) + [Passage("Your description", wish)]
        return self.run(
            chosen, sent, prompts.PERSON + ("" if film else prompts.PLAIN_CLOTHES), request,
            lambda value: {"person": replies.read_person(value, set(taken))},
            lambda result: (chosen + [result["person"]], person_passages(result["person"], "Character")))

    def picture(self, film, args):
        """The prompt for one picture: a portrait or view, a character sheet, an edit that fits someone
        from My characters into this film ("fit"), or an edit that gives a character of this film a face
        from My characters ("face"). Without a film, args["person"] is the subject."""
        want = args.get("want")
        kind = args.get("kind") if film else "characters"
        if want not in PROMPTS or kind not in ("characters", "places", "objects"):
            raise AppError("Choose what the picture is for first.")
        if kind != "characters" and want != "main" or not film and want in ("fit", "face"):
            raise AppError("That kind of picture is only for the characters of a film.")
        item = replies.pick(film[kind], args.get("id"), "item") if film else clean_person(args.get("person") or {})
        if not item["look"].strip():
            raise AppError("Describe the look first. The picture is made from it.")
        person, age = kind == "characters", ""
        if person:
            if not item["age"].strip():
                raise AppError("Give the character an age first.")
            # Someone marked under 18 stays so in the prompt, whatever age was typed later.
            age = "under 18" if is_minor(item) and is_adult_field(item["age"]) else item["age"].strip()
        wish = text(args.get("request"), "Your request", MAX_REQUEST)
        current = text(args.get("current"), "The picture prompt", MAX_PROMPT)
        data = {"look": item["look"]}
        sent = person_passages(item, "Character") if person else [
            Passage("Name", item["name"], False), Passage("Look", item["look"])]
        if person:
            data["age"] = age
        else:
            data["name"] = item["name"]
        if film:
            data.update(kind_of_film=_TYPES[film["type"]], visual_style=film["style"])
            sent.append(Passage("Visual style", film["style"]))
        if want == "fit":
            data["story"] = film["synopsis"] or film["idea"]
            sent.append(Passage("Story", data["story"]))
        if current:
            data["current_prompt"] = current
            sent.append(Passage("Picture prompt", current))
        task = "Write the prompt."
        if wish.strip():
            task = "Write the prompt again, changed as the user asks. The user's request: " + wish
            sent.append(Passage("Your request", wish))
        subject = {"characters": "PERSON", "places": "PLACE", "objects": "OBJECT"}[kind] if want == "main" else want.upper()

        def read(value):
            prompt = replies.words(value.get("prompt"), "The prompt", MAX_PROMPT)
            if person and not re.search(r"(?<!\w)%s(?!\d)" % re.escape(age), prompt, re.I):
                raise BadReply('The prompt must state the character\'s age exactly as "%s".' % age)
            result = {"prompt": prompt}
            if want == "fit":
                result["look"] = replies.words(value.get("look"), "The look", 4000)
            return result

        cast = film["characters"] if film else [item]
        return self.run(
            cast, [p for p in sent if p.text.strip()], prompts.PICTURES[subject], prompts.request(task, **data), read,
            lambda result: (cast, [Passage("Picture prompt", result["prompt"])]
                            + ([Passage("Look", result["look"])] if "look" in result else [])),
            model=self.settings.values()["prompt_model"], pictured=[item] if person else [])

    @staticmethod
    def _scene(film, scene, selected=None):
        names = {row["id"]: row["name"] for kind in ("characters", "places", "objects") for row in film[kind]}
        found = {"name": scene["name"], "place": names.get(scene["place"], ""), "light": scene["light"],
                 "mood": scene["mood"], "summary": scene["summary"], "layout": scene["layout"]}

        def shot(row):
            return {"what": row["what"], "speaker": names.get(row["line"]["who"], "") if row["line"] else "",
                    "line": row["line"]["text"] if row["line"] else "", "framing": row["framing"], "camera": row["camera"]}

        if selected:
            found["clips"] = [dict(
                {"id": c["id"]}, **shot(c), who=[names[who] for who in c["who"]],
                objects=[names[thing] for thing in c["objects"]], seconds=c["seconds"],
                cuts=[dict({"at": cut["at"]}, **shot(cut)) for cut in c["cuts"]], continues=c["continues"], end=c["end"],
                **({"selected": True} if c["id"] == selected else {})) for c in scene["clips"]]
        return found

    STEPS = {"outline": outline, "scenes": scenes, "clips": clips, "change": change, "person": person,
             "picture": picture, "video": video}

    def prepare(self, step, raw_film, args):
        """Check the request now, and return the slow part as a function."""
        if step not in self.STEPS:
            raise AppError("Unknown writer step.")
        if not isinstance(args, dict):
            raise AppError("The request was not valid.")
        if step in ("person", "picture") and raw_film is None:
            film = None
        else:
            film = clean_film(raw_film)
        if not self.settings.api_key():
            raise AppError("No OpenRouter key is set. Add it in Settings.", 400, "no_key")
        models = self.settings.values()
        if not (models["story_model"] or step in ("picture", "video") and models["prompt_model"]):
            raise AppError("Choose a writer model in Settings first.", 400, "no_model")
        return lambda: self.STEPS[step](self, film, args)
