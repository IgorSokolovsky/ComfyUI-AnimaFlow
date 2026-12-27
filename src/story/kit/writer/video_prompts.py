"""What the model is told when it writes a clip's video prompt. StoryKit adds the exact parts itself."""
from .prompts import _FORM

_VIDEO = """You write prompts for a video model. It makes one clip of a film, with sound, from your text and a few
reference pictures. It knows nothing about the story, so describe what the camera sees and what is heard.
StoryKit adds the picture numbers, ages, shot times and headings, so never write those yourself.
The data describes one clip. "people" are visible unless "only_heard" is true. "objects" are the props that must
look right. "shots" are the clip's shots in order; each new one is a hard cut. "starts_from" is where everybody and
everything is when the clip begins. "layout" holds for the whole scene.
Keep what must not change the same in every clip: who sits or stands on which side and faces which way, where the
door is, which hand holds what, and which side the camera stays on. Say left and right as the camera sees it.
A short clip has room for little. Give each person one or two clear actions per shot, in the order they happen.
If "carries_on" is true, the clip starts on the last frames of the clip before: the first shot holds that same view
for about 2 seconds, with no cut, no speech and no new action in that time. Describe the people fully all the same.
Everyone who speaks says the words in "line" exactly as they are written, in that shot, and nobody says anything else.
A person under 18 looks their age and wears complete everyday clothes.
If there is a "current_prompt", keep everything in it that the request does not touch.
Also return, as plain notes and not for the video model:
"end": where everybody and everything is in the last frame, and what each hand holds, in one or two sentences.
"layout": the fixed positions in this scene, for all its clips. Copy it when it is given, or decide it now.
"music": the film's music in one sentence. Copy it when it is given, or decide it now.
"""

SIX_SECTION = _VIDEO + """
"people": one entry for everyone in "people", with the same name. Say who they are in the story, then "Match" and the
face, hair and clothes to keep, then the voice and how it sounds in this clip. Say it when someone only listens.
"objects": one entry for each object, with the same name: what it looks like, its size, and what must stay the same.
"set": where the fixed things stand, who is on the left and on the right, which way they face, where the door is, and
which side the camera stays on.
"continuity": how the clip begins, which hand holds what, what moves and what stays still, and how it ends. When
something is easy to get wrong, such as a prop changing hands, give it its own short paragraph.
"style": the kind of film, the film stock and lens, the light and the colours. Follow "visual_style".
"shots": exactly one text for each shot, in order. Start with the framing and the camera move. Say where each person is
in the frame, what they do step by step and where they look. Write speech as NAME: “the line”, with the name in
capitals. Use these quotation marks for speech only. End the last shot on a held image, and describe it.
"audio": how the music begins and changes, the sounds that matter, and what stays clear under the speech. Do not
repeat the speech.
""" + _FORM + """
Form:
{"people": [{"name": "...", "text": "..."}], "objects": [{"name": "...", "text": "..."}], "set": "...",
 "continuity": "...", "style": "...", "shots": ["..."], "audio": "...", "end": "...", "layout": "...", "music": "..."}"""

OFFICIAL = _VIDEO + """
The data gives everyone and everything a "label", such as <Subject 1>, and a speaker mark, such as (S1).
In "summary" and "shots", always use the label instead of the name. When someone speaks, write the label with the
speaker mark, how the voice sounds, and the line as <d>[English] the line</d>. Someone with only a speaker mark is
heard and not seen: describe the voice, then the mark.
"people": one entry for everyone in "people", with the same name: face, hair, build and clothes, and nothing else. For
someone who is only heard, describe the voice.
"objects": one entry for each object, with the same name: shape, size, material and colour.
"place": the environment and what stands in it, in one sentence.
"summary": one short paragraph about the whole clip.
"style": one or two sentences about the look. Follow "visual_style".
"shots": exactly one text for each shot, in order, together 350 to 500 words. Start every shot after the first with
"the shot cuts to". Say the framing and the camera move (push in, pull out, pan, truck, tilt, arc, tracking or static,
with small or large amplitude, at slow or fast speed). When someone or something first appears, describe it again beside
its label. Then the positions in the frame, the actions step by step, the light and the sounds. Name every label in at
least one shot. End the last shot on a held image.
"soundscape": room tone and physical sounds, in one to three sentences, without speech.
"score": the music that only the audience hears: instruments, tempo and how it changes. Follow "music". Use "" for none.
""" + _FORM + """
Form:
{"people": [{"name": "...", "text": "..."}], "objects": [{"name": "...", "text": "..."}], "place": "...",
 "summary": "...", "style": "...", "shots": ["..."], "soundscape": "...", "score": "...", "end": "...", "layout": "...",
 "music": "..."}"""

INSTRUCTIONS = {"six_section": SIX_SECTION, "official": OFFICIAL}
