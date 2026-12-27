"""A stand-in for EasyMedia's project folder: project.json, ten generations a segment, the range check."""
import json
import os
import re
from pathlib import Path

VERSIONS = 10
ARTIFACTS = re.compile(r"(?:video|audio|locked_audio|render_latent|render_conditioning|context_conditioning|"
                       r"context_latent|context_latent_low|anchor_latent|anchor_latent_low)_(\d+)_(\d+)(?:\.[^.]+)?")
# The fields whose files its DELETE removes.
DELETED = ("video", "locked_audio", "latent", "render_latent", "context_latent", "context_latent_low",
           "render_conditioning", "context_conditioning")


def snap(boundary):
    """How EasyMedia moves a cut inside a chain: to the root's 5 + 17k grid."""
    lower = 5 + 17 * ((boundary - 5) // 17)
    return lower if boundary - lower <= 8 else lower + 17


class EasyMedia:
    def __init__(self, output, clock):
        self.root = Path(output) / "easy_media" / "projects"
        self.clock = clock

    def manifest(self, project):
        path = self.root / project / "project.json"
        return json.loads(path.read_text()) if path.is_file() else {"segments": {}}

    def _write(self, project, manifest):
        (self.root / project).mkdir(parents=True, exist_ok=True)
        (self.root / project / "project.json").write_text(json.dumps(manifest))

    def run(self, prompt):
        """Make the one selected segment of a filled workflow. Returns (project, index, number)."""
        inputs = next(n["inputs"] for n in prompt.values() if n["class_type"] == "easy multitrackProject")
        editor = next(n["inputs"] for n in prompt.values() if n["class_type"] == "easy multiTrackEditor")
        segments = json.loads(editor["track_data"])["tracks"][0]["segments"]
        assert inputs["project_save"] == "new" and inputs["segment_count"] == 1 and len(segments) > 1
        project, index = inputs["project_name"], inputs["segment_start_number"] - 1
        cuts = [0] + [snap(s["end_frame"]) for s in segments[:-1]]
        ranges = [[a, b] for a, b in zip(cuts, cuts[1:])]
        content = segments[index]["content"]
        manifest = self.manifest(project)
        segment = manifest["segments"].setdefault(str(index), {"generations": {}})
        frames = ranges[index][1] - ranges[index][0]
        if content["continuity_mode"] == "context":
            before = manifest["segments"].get(str(index - 1))
            assert before, "no context to carry on from"
            saved = before["generations"][str(before["active_generation"])]
            assert saved["context_timeline_range"] == ranges[index - 1], "the saved context does not match"
            assert 22 + frames + 17 <= 362, "too long for one run"
        else:
            assert frames <= 362
        generations = segment["generations"]
        folder = self.root / project
        folder.mkdir(parents=True, exist_ok=True)
        used = {}  # a number is taken by any file of the segment, recorded or not
        for path in folder.iterdir():
            match = ARTIFACTS.fullmatch(path.name)
            if match and int(match[1]) == index and 1 <= int(match[2]) <= VERSIONS:
                used.setdefault(int(match[2]), []).append(path.stat().st_mtime)
        free = [n for n in range(1, VERSIONS + 1) if n not in used]
        number = free[0] if free else min(used, key=lambda n: min(used[n]))
        now = self.clock() + 1
        names = {"video": "video_%d_%d.mp4" % (index, number),
                 "context_latent": "context_latent_%d_%d.safetensors" % (index, number)}
        for name in names.values():
            self.file(project, name, now, b"mp4 %d" % inputs["seed"])
        generations[str(number)] = dict(names, seed=inputs["seed"], updated_at=now,
                                        context_timeline_range=ranges[index])
        segment["active_generation"] = number
        self._write(project, manifest)
        return project, index, number

    def file(self, project, name, at, data=b"x"):
        path = self.root / project / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
        os.utime(str(path), (at, at))

    def _find(self, call):
        manifest = self.manifest(call["project_name"])
        segment = manifest["segments"][str(call["segment_index"])]
        name = call["file_path"].rsplit("/", 1)[1]
        assert call["file_path"] == "easy_media/projects/%s/%s" % (call["project_name"], name)
        number = next(k for k, v in segment["generations"].items() if v["video"] == name)
        return manifest, segment, number

    def select(self, call):
        manifest, segment, number = self._find(call)
        segment["active_generation"] = int(number)
        self._write(call["project_name"], manifest)

    def delete(self, call):
        manifest, segment, number = self._find(call)
        record = segment["generations"].pop(number)
        for field in DELETED:
            if record.get(field):
                (self.root / call["project_name"] / record[field]).unlink()
        self._write(call["project_name"], manifest)
