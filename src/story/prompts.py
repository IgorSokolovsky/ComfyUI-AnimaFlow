"""The fixed test prompts. There are no people in them and the user cannot edit them."""
from __future__ import annotations

PICTURE_PROMPT = (
    "A small white lighthouse with a red lamp room on a rocky coast at dusk. "
    "Dark wet rocks, calm sea with low waves, an orange and blue sky, the lamp is off. "
    "Wide shot, the lighthouse on the right third of the frame, cinematic soft light. "
    "No people, no text."
)

CLIP_1_PROMPT = """1. CHARACTERS
No people and no animals. The only subject is the small white lighthouse with a red lamp room from @Picture 1.

2. SET & SCREEN DIRECTION
The rocky coast at dusk from @Picture 1. The lighthouse stands on the right third of the frame, the open sea is on the left, dark wet rocks are in the foreground. Keep this layout.

3. CONTINUITY
The lighthouse keeps the same shape, colours and place as in @Picture 1. The sky, the rocks and the light stay the same.

4. VISUAL STYLE
Cinematic, natural colours, orange and blue dusk sky, soft light, gentle film grain.

5. SHOT TIMELINE
0\u20134s | Wide shot. The camera pushes in slowly toward the lighthouse. Low waves roll against the rocks. Halfway through, the lamp turns on and glows warm. One continuous shot, no cuts.

6. AUDIO
Soft wind, gentle sea and waves on the rocks. Nobody speaks. No music. No subtitles and no text on screen.
"""

CLIP_2_PROMPT = """1. CHARACTERS
No people and no animals. The only subject is the small white lighthouse with a red lamp room from @Picture 1, its lamp already on and glowing warm.

2. SET & SCREEN DIRECTION
The same rocky coast at dusk. The lighthouse stands on the right of the frame, the open sea is on the left, dark wet rocks are in the foreground.

3. CONTINUITY
Carry on from the last frame of the previous clip with the same framing, camera position, sky and light. The lighthouse keeps the same shape, colours and place.

4. VISUAL STYLE
Cinematic, natural colours, orange and blue dusk sky, soft light, gentle film grain.

5. SHOT TIMELINE
0\u20132s | The framing holds steady. The lamp glows and low waves keep rolling against the rocks.
2\u20134s | The beam of light sweeps slowly across the sea from right to left. One continuous shot, no cuts.

6. AUDIO
Soft wind, gentle sea and waves on the rocks. Nobody speaks. No music. No subtitles and no text on screen.
"""

CLIP_PROMPTS = {1: CLIP_1_PROMPT, 2: CLIP_2_PROMPT}
