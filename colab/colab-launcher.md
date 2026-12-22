# ComfyUI · Colab launcher

> **Generated** from [`colab_launcher_cells.py`](colab_launcher_cells.py) by [`build_colab_md.py`](build_colab_md.py) — edit the `.py`, then re-run `python colab/build_colab_md.py`. Don't hand-edit this file.

Mirror of colab/colab-launcher.html, as real Colab cells.
Paste each block into its own Colab cell (markers below).
All state lives in {GDRIVE_BASE}/launcher_config.json and persists across runtimes.
Every cell carries `#@title ... { display-mode: "form" }`, so Colab renders each
one as a titled form with its code hidden — no manual ⋮ → Form → Hide code step.
`#@title` must be the cell's FIRST line for that to work.

## 👉 Just want to run it? Open [`ComfyUI Launcher.ipynb`](ComfyUI%20Launcher.ipynb)

[`ComfyUI Launcher.ipynb`](ComfyUI%20Launcher.ipynb) is the **ready-to-use notebook** — the same three cells, already assembled. Download it and use *File → Upload notebook* in Colab (or open it from Drive), then run the cells top to bottom. It ships with **no saved outputs and no credentials**: the token field is blank and you fill it in yourself.

> **Re-exporting it?** Colab saves the ipywidgets state, your Google account name and id, and every cell's output into the `.ipynb`. A token typed into a form field lands in that saved state. **Clear all outputs and strip `metadata.widgets` before committing** — the first export of this notebook carried a live tunnel token.

The blocks below are the same cells, for reading or copying piecemeal.

## Cells at a glance

| # | Cell | Contains |
|---|---|---|
| 1 | [Drive mount](#cell-1) | — |
| 2 | [Backend](#cell-2) | defaults (seed for launcher_config.json on first run), config load / merge / save, step timing, ComfyUI requirements: skip the workflow-template media, Template media, fetched in the background at launch, shell helper: stream a command's output to a log callback, 01 Environment, 02 Node packs, Drive hardlink compatibility, 03 Extra pip, 04 Models, cold-start pre-warm, 05 Launch & tunnel, 06 Server log |
| 3 | [Control panel](#cell-3) | 01 Environment, 02 Node packs, 03 Extra pip, 04 Models, 05 Launch & tunnel, 06 Server log, 07 Config, assemble |

**Paste each cell below into its own Colab cell, in order.** They are not interchangeable: later cells use names earlier ones define, and cells shown as one block must stay one block.

<a id="cell-1"></a>

## Cell 1 — Drive mount

```python
#@title 🔧 Drive Mount (run once) { display-mode: "form" }
# (Run-once cell. Needs Google auth, so it stays outside the panel.)
# `#@title` must be the cell's FIRST line for Colab to render it as a form —
# keep it directly under the CELL marker, above every other comment.

from google.colab import drive
import os

drive.mount('/content/drive', force_remount=True)

GDRIVE_BASE = '/content/drive/MyDrive/ComfyUI'   # persistent data lives here
COMFY_PATH  = '/content/ComfyUI'                  # app on fast local disk

REQUIRED_FOLDERS = [
    'models/checkpoints', 'models/controlnet', 'models/vae',
    'models/upscale_models', 'models/latent_upscale_models', 'models/clip',
    'models/unet', 'models/loras', 'models/ipadapter', 'models/clip_vision',
    'models/text_encoders',
    'custom_nodes', 'input', 'output', 'temp', 'user', 'my_workflows', 'pip_cache',
]
for f in REQUIRED_FOLDERS:
    os.makedirs(os.path.join(GDRIVE_BASE, f), exist_ok=True)

print("Drive folders ready.")
```

<a id="cell-2"></a>

## Cell 2 — Backend

Sections inside this cell:

- `defaults (seed for launcher_config.json on first run)`
- `config load / merge / save`
- `step timing`
- `ComfyUI requirements: skip the workflow-template media`
- `Template media, fetched in the background at launch`
- `shell helper: stream a command's output to a log callback`
- `01 Environment`
- `02 Node packs`
- `Drive hardlink compatibility`
- `03 Extra pip`
- `04 Models`
- `cold-start pre-warm`
- `05 Launch & tunnel`
- `06 Server log`

```python
#@title 🔧 Launcher backend (run once) { display-mode: "form" }
import os, sys, json, copy, shutil, subprocess, time, signal, socket, contextlib, re

CONFIG_PATH = os.path.join(GDRIVE_BASE, 'launcher_config.json')
CN_DIR      = os.path.join(GDRIVE_BASE, 'custom_nodes')
# Local, NOT Drive (changed 2026-12-17 after measuring). A Drive cache saves a
# PyPI download and charges a FUSE read instead -- and the read is the slower of
# the two: the cached pass moved ~858 MB in 4m28s, about 3.2 MB/s, where Colab's
# link to PyPI is an order of magnitude quicker. /content is wiped each runtime,
# so this cache only helps WITHIN a session (a retry, a Force reinstall), which
# is exactly when it costs nothing. Flip back to the Drive path if a measured
# cold start ever says otherwise -- the timing line is the evidence either way.
PIP_CACHE   = '/content/pip_cache'
LOG_PATH    = '/content/comfy.log'
PIP         = [sys.executable, '-m', 'pip']
SYMLINKS    = ['models', 'custom_nodes', 'input', 'output', 'user', 'my_workflows']

# Persistent pip target on Drive: install node/extra deps here ONCE, reuse every
# session (Colab wipes site-packages each runtime, but Drive persists). Version-
# tagged so a Colab Python bump gets a fresh dir instead of a broken ABI mix.
PY_DEPS = os.path.join(GDRIVE_BASE, 'py_deps', f'py{sys.version_info.major}.{sys.version_info.minor}')
os.makedirs(PY_DEPS, exist_ok=True)

def register_pydeps():
    """Make PY_DEPS importable by EVERY python process this runtime — including the
    ComfyUI subprocess — by writing a .pth file into site-packages. `site` auto-loads
    it at interpreter startup (more reliable than PYTHONPATH, which depends on env
    plumbing) and APPENDS it, so Colab's CUDA-matched torch/numpy stay authoritative.
    site-packages is wiped each runtime, so we (cheaply) rewrite the .pth each time."""
    if PY_DEPS not in sys.path:
        sys.path.append(PY_DEPS)
    import sysconfig, site as _site
    candidates = []
    try: candidates.append(sysconfig.get_path("purelib"))
    except Exception: pass
    try: candidates += _site.getsitepackages()
    except Exception: pass
    for sp in candidates:
        try:
            if sp and os.path.isdir(sp) and os.access(sp, os.W_OK):
                with open(os.path.join(sp, "zzz_comfy_pydeps.pth"), "w") as f:
                    f.write(PY_DEPS + "\n")
                return sp
        except Exception:
            continue
    return None

_PTH_DIR = register_pydeps()

def _pydeps_env():
    """Belt-and-suspenders: also expose PY_DEPS via PYTHONPATH (helps pip's resolver
    recognise already-target-installed packages so re-runs are fast no-ops)."""
    pp = PY_DEPS + (os.pathsep + os.environ["PYTHONPATH"] if os.environ.get("PYTHONPATH") else "")
    return {"PYTHONPATH": pp}

def _dist_present(spec):
    """Is this pip spec already installed (base env OR PY_DEPS, which is on sys.path)?
    Checks by distribution name so import-name!=package-name doesn't matter."""
    from importlib import metadata
    import re as _re2
    name = _re2.split(r"[<>=!~;\[\s]", spec.strip())[0]
    if not name:
        return True
    try:
        metadata.version(name); return True
    except Exception:
        return False

def _pydeps_has_content():
    """True once the Drive deps folder holds at least one installed package."""
    try:
        return any(e not in ("bin", "__pycache__") for e in os.listdir(PY_DEPS))
    except Exception:
        return False

# ---- defaults (seed for launcher_config.json on first run) ------------------
DEFAULT_CONFIG = {
    "version": 1,
    "paths": {"gdrive_base": GDRIVE_BASE, "comfy_path": COMFY_PATH},
    # comfy_ref_mode: "master" = track the branch tip · "pin" = check out comfy_ref
    # (a tag/sha). Pin when master regresses; ComfyUI cuts patch tags (v0.28.1+) on a
    # release branch, so a tag is NOT simply "master + fixes" — it diverges from it.
    # frontend_override off → ComfyUI uses the comfyui-frontend-package pinned by the
    # checked-out ref's requirements.txt. On → launch with --front-end-version, which
    # downloads that build from GitHub releases instead. Independent of comfy_ref: the
    # UI bugs live in the frontend, so this pins the UI without moving the repo.
    "settings": {"packs_update_mode": "pull", "env_force_reqs": False, "tail_lines": 40,
                 "comfy_ref_mode": "master", "comfy_ref": "v0.28.3",
                 "frontend_override": False,
                 "frontend_version": "Comfy-Org/ComfyUI_frontend@1.48.5",
                 "ngx_unsigned_load": False},
    "node_packs": [
        {"name": "ComfyUI-AnimaFlow",             "url": "https://github.com/IgorSokolovsky/ComfyUI-AnimaFlow.git",    "enabled": True},
        {"name": "ComfyUI_IPAdapter_plus",        "url": "https://github.com/cubiq/ComfyUI_IPAdapter_plus.git",        "enabled": True},
        {"name": "comfyui_controlnet_aux",        "url": "https://github.com/Fannovel16/comfyui_controlnet_aux.git",   "enabled": True},
        {"name": "ComfyUI_essentials",            "url": "https://github.com/cubiq/ComfyUI_essentials.git",            "enabled": True},
        {"name": "was-node-suite-comfyui",        "url": "https://github.com/WASasquatch/was-node-suite-comfyui.git",  "enabled": True},
        {"name": "rgthree-comfy",                 "url": "https://github.com/rgthree/rgthree-comfy.git",               "enabled": True},
        {"name": "ComfyUI-Custom-Scripts",        "url": "https://github.com/pythongosssss/ComfyUI-Custom-Scripts.git","enabled": True},
        {"name": "ComfyUI-KJNodes",               "url": "https://github.com/kijai/ComfyUI-KJNodes.git",               "enabled": True},
        {"name": "ComfyUI-RMBG",                  "url": "https://github.com/1038lab/ComfyUI-RMBG.git",                "enabled": True},
        {"name": "ComfyUI-Lora-Manager",          "url": "https://github.com/willmiao/ComfyUI-Lora-Manager.git",       "enabled": True},
        {"name": "ComfyUI_Comfyroll_CustomNodes", "url": "https://github.com/Suzie1/ComfyUI_Comfyroll_CustomNodes.git","enabled": True},
        {"name": "cg-use-everywhere",             "url": "https://github.com/chrisgoringe/cg-use-everywhere.git",      "enabled": True},
        {"name": "Civicomfy",                     "url": "https://github.com/MoonGoblinDev/Civicomfy.git",             "enabled": True},
        {"name": "ComfyUI-EasyIllustrious",       "url": "https://github.com/regiellis/ComfyUI-EasyIllustrious.git",   "enabled": True},
        {"name": "ComfyUI-EasyUseAnima",          "url": "https://github.com/n0va39/ComfyUI-EasyUseAnima.git",         "enabled": True},
        {"name": "ComfyUI-Pixaroma",              "url": "https://github.com/pixaroma/ComfyUI-Pixaroma.git",           "enabled": True},
        {"name": "comfyui_model_installer",       "url": "https://github.com/gignit/comfyui_model_installer.git",      "enabled": True},
        {"name": "ComfyUI-Crystools",             "url": "https://github.com/crystian/ComfyUI-Crystools.git",          "enabled": True},
        {"name": "Anima_Regional_Canvas",         "url": "https://github.com/ukr8b3g-cmyk/Anima_Regional_Canvas.git",  "enabled": True},
    ],
    "extra_pip": 'deepdiff piexif dpath open_clip_torch "kornia==0.7.3"',
    "models": [
        {"folder": "models/clip_vision",     "file": "CLIP-ViT-H-14-laion2B-s32B-b79K.safetensors", "url": "https://huggingface.co/h94/IP-Adapter/resolve/main/models/image_encoder/model.safetensors",                          "enabled": True},
        {"folder": "models/ipadapter",       "file": "ip-adapter-plus_sdxl_vit-h.safetensors",      "url": "https://huggingface.co/h94/IP-Adapter/resolve/main/sdxl_models/ip-adapter-plus_sdxl_vit-h.safetensors",             "enabled": True},
        {"folder": "models/ipadapter",       "file": "ip-adapter-plus-face_sdxl_vit-h.safetensors", "url": "https://huggingface.co/h94/IP-Adapter/resolve/main/sdxl_models/ip-adapter-plus-face_sdxl_vit-h.safetensors",        "enabled": True},
        {"folder": "models/controlnet",      "file": "OpenPoseXL2.safetensors",                     "url": "https://huggingface.co/thibaud/controlnet-openpose-sdxl-1.0/resolve/main/OpenPoseXL2.safetensors",                 "enabled": True},
        {"folder": "models/controlnet",      "file": "diffusers_xl_depth_full.safetensors",         "url": "https://huggingface.co/diffusers/controlnet-depth-sdxl-1.0/resolve/main/diffusion_pytorch_model.safetensors",     "enabled": True},
        {"folder": "models/upscale_models",  "file": "4x_NMKD-Siax_200k.pth",                       "url": "https://icedrive.net/1/43GNBihZyi",                                                                                    "enabled": True},
        {"folder": "models/text_encoders",   "file": "qwen_3_06b_base.safetensors",                 "url": "https://huggingface.co/circlestone-labs/Anima/resolve/main/split_files/text_encoders/qwen_3_06b_base.safetensors",  "enabled": True},
    ],
    "tunnel": {"pinggy_token": "", "remember_token": True},
}

# ---- config load / merge / save --------------------------------------------
def _pack_key(p):  return p.get("name", "")
def _model_key(m): return m.get("folder", "") + "/" + m.get("file", "")

def _merge_list(saved_list, default_list, key_fn, seen_keys):
    """Saved list is authoritative for membership + flags. Append only defaults
    that are genuinely NEW (never seen before), so UI-removed packs stay removed."""
    result = [copy.deepcopy(x) for x in saved_list]
    have = {key_fn(x) for x in result}
    seen = set(seen_keys)
    for d in default_list:
        k = key_fn(d)
        if k not in seen and k not in have:
            result.append(copy.deepcopy(d))
            have.add(k)
        seen.add(k)
    return result, sorted(seen)

def load_config():
    saved = {}
    if os.path.exists(CONFIG_PATH):
        try:
            with open(CONFIG_PATH) as f:
                saved = json.load(f)
        except Exception as e:
            print("⚠ config parse error — starting from defaults:", e)
            saved = {}
    cfg = copy.deepcopy(DEFAULT_CONFIG)
    for sect in ("paths", "settings", "tunnel"):
        cfg[sect].update(saved.get(sect, {}))
    cfg["extra_pip"] = saved.get("extra_pip", cfg["extra_pip"])
    cfg["node_packs"], cfg["_seen_default_packs"] = _merge_list(
        saved.get("node_packs", []), DEFAULT_CONFIG["node_packs"],
        _pack_key, saved.get("_seen_default_packs", []))
    cfg["models"], cfg["_seen_default_models"] = _merge_list(
        saved.get("models", []), DEFAULT_CONFIG["models"],
        _model_key, saved.get("_seen_default_models", []))
    return cfg

def save_config(cfg):
    tmp = CONFIG_PATH + ".tmp"
    with open(tmp, "w") as f:
        json.dump(cfg, f, indent=2)
    os.replace(tmp, CONFIG_PATH)   # atomic — never leaves a half-written file

# ---- step timing ------------------------------------------------------------
# A Colab cold start is dominated by costs that are easy to mis-attribute: a
# 109 MB ComfyUI clone, a pip pass, and thousands of small Drive/FUSE reads at
# node-import time. Reading the code tells you which steps EXIST, never which
# one costs the minutes -- so every expensive step is measured, printed inline,
# and appended to Drive. One cold start then answers the question, and the same
# file is the before/after evidence for any boot-time change.
TIMINGS_PATH = os.path.join(GDRIVE_BASE, "launcher_timings.jsonl")
_TIMINGS = []          # [(label, seconds)] for this runtime, across button presses

def _fmt_dur(s):
    return f"{s:.1f}s" if s < 60 else f"{int(s // 60)}m {int(s % 60):02d}s"

@contextlib.contextmanager
def timed(label, log):
    """Measure a step, log it inline, and remember it for `timing_summary`.
    The record is written in `finally`, so a step that RAISES still reports what
    it cost -- a step that dies slowly is exactly the one worth seeing."""
    t0 = time.monotonic()
    try:
        yield
    finally:
        dt = time.monotonic() - t0
        _TIMINGS.append((label, dt))
        log(f"   \u23f1 {label} \u2014 {_fmt_dur(dt)}")

def timing_summary(log, note=""):
    """Everything measured this runtime, slowest first. Also appends one line to
    TIMINGS_PATH (Drive, so it outlives the runtime) -- that file is how a change
    gets proved faster rather than assumed faster. Never raises: a failed write
    must not take the launch down with it."""
    if not _TIMINGS:
        return
    total = sum(d for _, d in _TIMINGS)
    width = max(len(l) for l, _ in _TIMINGS)
    log("")
    log(f"\u23f1 Cold-start breakdown \u2014 total measured {_fmt_dur(total)}")
    for label, dt in sorted(_TIMINGS, key=lambda x: -x[1]):
        share = (dt / total * 100) if total else 0.0
        log(f"   {label.ljust(width)}  {_fmt_dur(dt).rjust(8)}  {share:4.1f}%")
    try:
        with open(TIMINGS_PATH, "a") as f:
            f.write(json.dumps({"at": time.strftime("%Y-%m-%d %H:%M:%S"),
                                "note": note,
                                "total_s": round(total, 1),
                                "steps": [[l, round(d, 1)] for l, d in _TIMINGS]}) + "\n")
    except Exception as e:
        log(f"   (couldn't append to {TIMINGS_PATH}: {e})")

_IMPORT_TIMES_RE = re.compile(r"^\s*([0-9.]+) seconds(?: \(IMPORT FAILED\))?:\s*(.+)$")

def report_node_import_times(log, top=12):
    """ComfyUI prints its own 'Import times for custom nodes:' table at the end of
    boot. On Colab that table IS the Drive/FUSE evidence: custom_nodes is a symlink
    to Drive, so a slow import there is a slow READ, not slow Python. Re-surface the
    worst offenders instead of leaving them buried mid-log."""
    try:
        lines = open(LOG_PATH).read().splitlines()
        start = max(i for i, l in enumerate(lines) if "Import times for custom nodes" in l)
    except Exception:
        return                      # no log, or ComfyUI never got that far
    rows = []
    for l in lines[start + 1:]:
        m = _IMPORT_TIMES_RE.match(l)
        if not m:
            break                   # the table ends at the first non-matching line
        rows.append((float(m.group(1)), m.group(2).strip()))
    if not rows:
        return
    total = sum(s for s, _ in rows)
    rows.sort(reverse=True)
    log("")
    log(f"\u23f1 Custom-node imports \u2014 {len(rows)} nodes, {_fmt_dur(total)} total")
    for secs, path in rows[:top]:
        log(f"   {_fmt_dur(secs).rjust(8)}  {os.path.basename(path.rstrip('/')) or path}")
    if len(rows) > top:
        rest = total - sum(s for s, _ in rows[:top])
        log(f"   \u2026 {len(rows) - top} more, {_fmt_dur(rest)} between them")

# ---- ComfyUI requirements: skip the workflow-template media -----------------
# Measured 2026-12-17: one pip pass was 4m28s of a 4m37s bootstrap (96%), and
# 659 MB of the ~858 MB it installed was workflow-template MEDIA -- example
# images and videos for the templates browser, nothing ComfyUI needs to run.
# `comfyui-workflow-templates` requires its seven media packages
# UNCONDITIONALLY (they are published as extras too, which is the only reason
# skipping them is possible at all), so the one way past them is to install that
# package with --no-deps and put its two non-media parts (core + json) back.
# Cost: the templates browser loses its thumbnails/previews.
# Set to False for a stock install.
SKIP_TEMPLATE_MEDIA = True
_TEMPLATES_PKG = "comfyui-workflow-templates"

def _split_templates_requirement(req_text):
    """requirements.txt text -> (text with the workflow-templates line REMOVED,
    that line). `(text, None)` when the line isn't there at all -- a ComfyUI that
    doesn't ship templates, or one that renamed the package -- so the caller falls
    back to a stock install instead of guessing."""
    kept, found = [], None
    for line in req_text.splitlines():
        # maxsplit by KEYWORD: passing it positionally is deprecated as of Python
        # 3.13 (Colab is on 3.13.18) and warns on every requirements line.
        head = re.split(r"[=<>!~\[;# ]", line.strip(), maxsplit=1)[0].strip().lower().replace("_", "-")
        if head == _TEMPLATES_PKG:
            found = line.strip()
        else:
            kept.append(line)
    return "\n".join(kept) + "\n", found

def _templates_core_requirements(log):
    """The non-media parts the meta package pins (core + json), read from the
    metadata of the copy just installed -- so a ComfyUI version bump carries the
    right pins automatically instead of them being hardcoded here and rotting.
    `None` if the metadata can't be read, which makes the caller fall back to a
    stock install rather than leave ComfyUI with half a templates package."""
    try:
        import importlib, importlib.metadata as md
        importlib.invalidate_caches()
        reqs = md.distribution(_TEMPLATES_PKG).requires or []
    except Exception as e:
        log(f"   · couldn't read {_TEMPLATES_PKG} metadata ({e})")
        return None
    out = []
    for r in reqs:
        if ";" in r:                 # an `extra == ...` variant of a pin already listed
            continue
        base = r.strip()
        low = base.lower()
        if "-core" in low or "-json" in low:
            out.append(base)
    return out or None

def install_comfy_requirements(force, log):
    """ComfyUI's own requirements.txt, minus 659 MB of template media when
    SKIP_TEMPLATE_MEDIA is on. Every failure path falls back to the stock install:
    a slow boot is a far better outcome than a subtly incomplete one."""
    req_path = os.path.join(COMFY_PATH, "requirements.txt")
    base = PIP + ["install", "--cache-dir", PIP_CACHE] + (["--force-reinstall"] if force else [])

    def _stock(label):
        with timed(label, log):
            _run(base + ["-r", req_path], log)

    if not SKIP_TEMPLATE_MEDIA:
        _stock("pip: ComfyUI requirements (stock, media included)")
        return
    try:
        filtered, tmpl_line = _split_templates_requirement(open(req_path).read())
    except Exception as e:
        log(f"   · couldn't read requirements.txt ({e})")
        _stock("pip: ComfyUI requirements")
        return
    if tmpl_line is None:
        log(f"   · no {_TEMPLATES_PKG} pin in requirements.txt — installing stock")
        _stock("pip: ComfyUI requirements")
        return

    try:
        # tempfile, not a hardcoded /content path: this helper must never be the
        # reason a bootstrap dies, and an unwritable path would otherwise raise
        # straight through the caller.
        import tempfile
        fd, tmp_req = tempfile.mkstemp(prefix="comfy_reqs_no_templates_", suffix=".txt")
        with os.fdopen(fd, "w") as f:
            f.write(filtered)
    except Exception as e:
        log(f"   · couldn't stage a filtered requirements file ({e})")
        _stock("pip: ComfyUI requirements")
        return
    log(f"   · skipping workflow-template media (~659 MB) · keeping {tmpl_line}")
    with timed("pip: ComfyUI requirements (no template media)", log):
        _run(base + ["-r", tmp_req], log)
    with timed("pip: workflow-templates (--no-deps)", log):
        _run(base + ["--no-deps", tmpl_line], log)
    core = _templates_core_requirements(log)
    if core:
        log(f"   · restoring non-media parts: {', '.join(core)}")
        with timed("pip: workflow-templates core + json", log):
            _run(base + core, log)
        # pip prints a red ERROR block here listing the seven media packages as
        # "not installed". That IS this feature working -- the dependency graph is
        # deliberately incomplete -- and the install itself succeeds. Said out loud
        # because an unexplained ERROR in a boot log is where people stop reading.
        # Not suppressed with --no-warn-conflicts: that would also hide a REAL
        # conflict in this same call.
        log("   · note: pip reports the 7 media packages as missing. Expected — "
            "that is the skip working, not a failure.")
    else:
        log("   ⚠ couldn't pin core/json — falling back to the stock templates install")
        with timed("pip: workflow-templates (stock fallback)", log):
            _run(base + [tmpl_line], log)

# ---- Template media, fetched in the background at launch --------------------
# The bootstrap skips the 659 MB of template media (SKIP_TEMPLATE_MEDIA, above),
# which is what costs the templates browser its thumbnails. This puts them back
# without putting the time back: the download starts when Launch is pressed and
# runs in parallel with the Drive pre-warm, so on a cold start it is finished
# long before ComfyUI needs it.
#
# Why AT launch and not AFTER it (asked for after, 2026-12-22): ComfyUI builds
# its /templates/ asset map ONCE, at server start (FrontendManager.
# template_asset_map, which stat()s all ~1,900 assets), and the route serves
# only that frozen map. Media that lands after the server is up is invisible
# until the next restart -- so "after launch" would mean thumbnails never, or a
# restart every session.
#
# Why LOCAL and not Drive py_deps: that same startup map stat()s every asset, and
# 1,090 of them are media. On local disk that is free; on Drive FUSE it is an
# unmeasured cost on the one path this launcher exists to keep short. Local
# also means it is re-downloaded per runtime: 8 packages, ~1.4 GB of wheels as of
# 2026-12-22 (it was 659 MB installed / 7 packages on 2026-12-17 -- it grows), so
# ~8 s of network at the measured 159-194 MB/s plus the unpack, all off the
# critical path.
#
# Verified against the real packages (2026-12-22, templates 0.11.144): with core
# + json only -- this launcher's state before this step -- 826 assets resolve and
# exactly 1,090 do not, every one of them media; installing a media package with
# --no-deps makes its own assets resolve through the same get_asset_path() lookup
# ComfyUI uses, and nothing else changes.
TEMPLATE_MEDIA_AT_LAUNCH = True
# How long ComfyUI waits for an unfinished download before starting without it.
# Only matters when the pre-warm didn't already cover the download (pre-warm off,
# or a very slow PyPI). Past this, ComfyUI starts and the log says to Restart.
TEMPLATE_MEDIA_WAIT_S = 120

_PIN_RE = re.compile(r"^\s*([A-Za-z0-9][A-Za-z0-9._-]*)\s*\(?\s*==\s*([^\s);,]+)")

def _templates_media_requirements(log):
    """The media packages the installed templates meta-package pins, read from its
    metadata -- so a ComfyUI bump carries the right versions automatically. None
    when the metadata can't be read (the caller then just skips the step)."""
    try:
        import importlib, importlib.metadata as md
        importlib.invalidate_caches()
        reqs = md.distribution(_TEMPLATES_PKG).requires or []
    except Exception as e:
        log(f"   · template media: couldn't read {_TEMPLATES_PKG} metadata ({e})")
        return None
    # `;` lines are the `extra == ...` copies of pins already listed unconditionally.
    pins = [r.strip() for r in reqs if ";" not in r and "-media-" in r.lower()]
    return pins or None

def _pin_satisfied(pin):
    """True when `name==version` is installed at exactly that version. A pin this
    can't parse counts as unsatisfied: installing something already there costs a
    few seconds, while wrongly skipping it costs the thumbnails."""
    m = _PIN_RE.match(pin)
    if not m:
        return False
    try:
        import importlib.metadata as md
        return md.version(m.group(1)) == m.group(2)
    except Exception:
        return False

def start_template_media_install(log):
    """Kick off the download in a background thread and return a job handle, or
    None when there is nothing to do. Never raises: a missing thumbnail is not
    worth a failed launch.

    The worker captures pip's output instead of streaming it: in Colab only the
    main thread's log lines reach the browser, so it reports through the job dict
    and finish_template_media_install() logs the result."""
    if not TEMPLATE_MEDIA_AT_LAUNCH:
        return None
    pins = _templates_media_requirements(log)
    if not pins:
        return None
    missing = [p for p in pins if not _pin_satisfied(p)]
    if not missing:
        log(f"✔ template media present ({len(pins)} package(s))")
        return None
    import threading
    job = {"t0": time.monotonic(), "pins": missing, "rc": None, "tail": ""}
    def _work():
        try:
            # --no-deps: these are data-only wheels pinned exactly; resolving would
            # only re-walk the templates graph the bootstrap deliberately cut.
            # errors="replace": a non-UTF-8 byte in pip's output must not be the
            # reason the result goes missing.
            r = subprocess.run(PIP + ["install", "--cache-dir", PIP_CACHE,
                                      "--no-deps", "--disable-pip-version-check"] + missing,
                               capture_output=True, text=True, errors="replace")
            job["rc"], job["tail"] = r.returncode, (r.stdout + r.stderr)[-1500:]
        except Exception as e:
            job["rc"], job["tail"] = -1, f"{type(e).__name__}: {e}"
    th = threading.Thread(target=_work, name="template-media", daemon=True)
    job["thread"] = th
    th.start()
    log(f"▸ template media: fetching {len(missing)} package(s) in the background…")
    return job

def finish_template_media_install(job, log, wait_s=None):
    """Called just before ComfyUI starts. Waits at most `wait_s` for the worker,
    then reports. Returns True only when the media is installed and ComfyUI will
    therefore serve the thumbnails this session."""
    if job is None:
        return False
    wait_s = TEMPLATE_MEDIA_WAIT_S if wait_s is None else wait_s
    th = job["thread"]
    if th.is_alive():
        log(f"   · waiting up to {wait_s}s for template media to finish…")
        th.join(wait_s)
    if th.is_alive():
        # The Restart alone is not enough: ComfyUI's cache middleware sends a 404 for
        # an image with Cache-Control "public, max-age=3600", so the browser keeps
        # each thumbnail it already failed on for an hour, and a hard refresh doesn't
        # clear it (the template browser loads them after page load). Measured
        # 2026-12-22: "404 Not Found (from disk cache)" half an hour after the server
        # was serving 200.
        log("   ⚠ template media still downloading — starting ComfyUI without it. "
            "Thumbnails appear after the next Restart; in a tab that already "
            "showed them missing, tick DevTools → Network → Disable cache "
            "(ComfyUI tells browsers to keep image 404s for 1 h).")
        return False
    took = _fmt_dur(time.monotonic() - job["t0"])
    if job["rc"] == 0:
        log(f"✔ template media installed · {len(job['pins'])} package(s) · {took}")
        return True
    log(f"   ⚠ template media install failed (rc={job['rc']}, {took}) — thumbnails stay off")
    for line in job["tail"].strip().splitlines()[-6:]:
        log("     " + line)
    return False

# ---- shell helper: stream a command's output to a log callback --------------
def _run(cmd, log, cwd=None, extra_env=None):
    # git/pip/wget block-buffer when their stdout is a pipe (not a TTY), so
    # output wouldn't stream. Force line buffering: stdbuf on the command +
    # PYTHONUNBUFFERED for any Python child (pip). Without this only the last
    # chunk appears, long after the step "looks" frozen.
    env = dict(os.environ, PYTHONUNBUFFERED="1")
    if extra_env:
        env.update(extra_env)
    if shutil.which("stdbuf"):
        cmd = ["stdbuf", "-oL", "-eL"] + list(cmd)
    proc = subprocess.Popen(cmd, cwd=cwd, env=env, stdout=subprocess.PIPE,
                            stderr=subprocess.STDOUT, text=True, bufsize=1)
    for line in proc.stdout:
        log(line.rstrip())
    proc.wait()
    return proc.returncode

def _git_head(path):
    return subprocess.run(["git", "-C", path, "rev-parse", "HEAD"],
                          capture_output=True, text=True).stdout.strip()

def _install_reqs(path, log):
    req = os.path.join(path, "requirements.txt")
    if os.path.exists(req):
        log("   · installing requirements…")
        with timed(f"pip: {os.path.basename(path.rstrip('/'))} requirements → Drive deps", log):
            _run(PIP + ["install", "--cache-dir", PIP_CACHE, "--target", PY_DEPS, "-r", req],
                 log, extra_env=_pydeps_env())
    else:
        log("   · no requirements.txt")

# ---- 01 Environment ---------------------------------------------------------
def link_drive_folders(log):
    for name in SYMLINKS:
        target = os.path.join(GDRIVE_BASE, name)
        os.makedirs(target, exist_ok=True)
        source = os.path.join(COMFY_PATH, name)
        if os.path.islink(source):
            os.unlink(source)
        elif os.path.isdir(source):
            shutil.rmtree(source)
        os.symlink(target, source)
    log(f"   · {len(SYMLINKS)} symlinks OK")

def _comfy_version(log):
    """Log what we actually ended up on: the version string ComfyUI reports plus the
    nearest tag. Master's comfyui_version.py lags its own patch tags (it still says
    0.28.0 while v0.28.3 exists), so print both or the log is misleading."""
    ver = "?"
    try:
        with open(os.path.join(COMFY_PATH, "comfyui_version.py")) as f:
            for line in f:
                if "__version__" in line:
                    ver = line.split("=", 1)[1].strip().strip("\"'")
                    break
    except Exception:
        pass
    desc = subprocess.run(["git", "-C", COMFY_PATH, "describe", "--tags", "--always"],
                          capture_output=True, text=True).stdout.strip()
    log(f"   · ComfyUI {ver}  (git {desc or _git_head(COMFY_PATH)[:8]})")

def checkout_comfy(ref, log):
    """ref = "" → track master's tip · ref = "v0.28.3"/sha → detached checkout.

    checkout needs -f because link_drive_folders() has replaced tracked dirs
    (models/, input/, custom_nodes/, user/) with symlinks, so git sees them as
    deleted and refuses a clean switch.

    IMPORTANT: -f DROPS those symlinks — git deletes each one and restores the real
    tracked dir (models/put_checkpoints_here, input/example.png …) in its place. The
    Drive data is never touched (git replaces the link, it does not write through
    it), but ComfyUI would then read local /content instead of Drive. That is why
    bootstrap_env() must call link_drive_folders() AFTER this — do not reorder.

    Only master gets a pull; a tag checkout is a detached HEAD, where `git pull`
    fails."""
    _run(["git", "-C", COMFY_PATH, "fetch", "--tags", "--force", "origin"], log)
    target = ref or "master"
    log(f"▸ checkout ComfyUI @ {target}")
    if _run(["git", "-C", COMFY_PATH, "checkout", "-f", target], log) != 0:
        log(f"   ✖ no such ref '{target}' — staying put. Check the tag name.")
        return False
    if not ref:
        _run(["git", "-C", COMFY_PATH, "pull", "--ff-only"], log)
    _comfy_version(log)
    return True

def bootstrap_env(force, log, ref=""):
    if not os.path.exists(COMFY_PATH):
        log("▸ cloning ComfyUI…")
        # full clone (no --depth): a shallow one has no tags to check out
        with timed("clone ComfyUI (109 MB, full history)", log):
            _run(["git", "clone", "https://github.com/Comfy-Org/ComfyUI.git", COMFY_PATH], log)
        with timed("checkout ComfyUI", log):
            checkout_comfy(ref, log)
    else:
        log("▸ git fetch ComfyUI")
        with timed("fetch + checkout ComfyUI", log):
            checkout_comfy(ref, log)

    log("▸ pip install ComfyUI requirements" + ("  (--force-reinstall)" if force else ""))
    install_comfy_requirements(force, log)

    log("▸ symlinking Drive folders")
    with timed("symlink Drive folders", log):
        link_drive_folders(log)

    mgr = os.path.join(CN_DIR, "ComfyUI-Manager")
    if not os.path.exists(mgr):
        log("▸ installing ComfyUI-Manager")
        with timed("clone ComfyUI-Manager", log):
            _run(["git", "clone", "https://github.com/ltdrdata/ComfyUI-Manager.git", mgr], log)
    else:
        log("▸ ComfyUI-Manager present")

    # Manager's OWN requirements -> Drive deps, every bootstrap.
    #
    # Manager's prestartup_script checks that git/toml/rich/chardet/nh3 import
    # and, on ModuleNotFoundError, runs `pip install -r requirements.txt` with NO
    # --target -- so they land in the runtime's site-packages, which Colab wipes.
    # The check therefore fails on every cold start and Manager pip-installs
    # before ComfyUI has even started: measured at 62s, and flat at 62.0s/62.1s
    # whether Drive was warm or cold, which is how we know it is pip and network
    # rather than FUSE.
    #
    # It was missed because Manager is cloned HERE, not listed in `node_packs`,
    # and `install_all_reqs` only walks that list -- so every other pack's deps
    # were persisted to Drive and Manager's never were.
    #
    # Repeat runs are a fast no-op: `_pydeps_env` puts PY_DEPS on PYTHONPATH so
    # pip recognises what is already installed there.
    _install_reqs(mgr, log)

    try:
        import torch
        dev = torch.cuda.get_device_name(0) if torch.cuda.is_available() else "None"
        log(f"CUDA: {torch.cuda.is_available()} · {dev}")
    except Exception as e:
        log(f"torch check skipped: {e}")
    log("✔ Environment ready.")
    timing_summary(log, note="environment")

# ---- 02 Node packs ----------------------------------------------------------
def sync_packs(cfg, log):
    mode = cfg["settings"]["packs_update_mode"]
    os.makedirs(CN_DIR, exist_ok=True)
    packs = [p for p in cfg["node_packs"]
             if p.get("enabled", True) and p.get("name") and p.get("url")]
    log(f"Mode: {mode} · {len(packs)} pack(s)")
    installed = 0
    for p in packs:
        name, url = p["name"], p["url"]
        path = os.path.join(CN_DIR, name)
        log(f"▸ {name}")
        if not os.path.exists(path):
            log("   · cloning…")
            with timed(f"clone pack {name}", log):
                rc_clone = _run(["git", "clone", url, path], log)
            if rc_clone != 0:
                log("   ✗ clone failed"); continue
            _install_reqs(path, log); installed += 1
            continue
        if mode == "skip":
            log("   · exists — skipping"); continue
        before = _git_head(path)
        if name in DRIVE_LINK_PACKS:
            revert_drive_link_patch(path, log)
        _run(["git", "-C", path, "pull", "--ff-only"], log)
        after = _git_head(path)
        if before != after:
            log(f"   · updated {before[:7]} → {after[:7]}")
        else:
            log("   · already up to date")
        if before != after or mode == "force":
            _install_reqs(path, log); installed += 1
    log(f"✔ Done · {installed} pack(s) touched requirements.")
    apply_drive_link_patch(log)
    _PREWARM_DONE.clear()   # new/updated pack files are cold again
    timing_summary(log, note="packs")

# ---- Drive hardlink compatibility -------------------------------------------
# Google Drive's FUSE mount has no hardlinks: os.link() there fails with EPERM
# (errno 1), always. A pack that backs a file up by hardlinking it before an
# overwrite therefore cannot publish to Drive -- ComfyUI-Easy-Media's
# publish_h3_project_artifacts() does exactly that, and it kills a finished render
# at the final step, AFTER the sampling is paid for (measured 2026-12-21: 318 s of
# H3 sampling lost to it, twice).
#
# custom_nodes is a symlink to Drive, so a hand-applied patch does persist across a
# cold start. What breaks it is sync_packs' own `git pull --ff-only`: a locally
# modified file makes the pull refuse, so the pack silently stops updating. Hence
# the pair below -- revert ours before pulling, re-apply after -- which keeps both
# the fix and the updates.
DRIVE_LINK_PACKS = ["ComfyUI-Easy-Media"]
_LINK_MARKER = "_link_or_copy"
_LINK_HELPER = '''

def _link_or_copy(src, dst):
    """Drive/FUSE has no hardlinks (EPERM) -- fall back to a copy.
    Injected by the AnimaFlow Colab launcher (DRIVE_LINK_PACKS); safe to delete."""
    import os as _os, shutil as _shutil
    try:
        if _os.path.lexists(dst):
            _os.remove(dst)
    except OSError:
        pass
    try:
        _os.link(src, dst)
    except OSError:
        _shutil.copy2(src, dst)
'''

def _pack_py_files(pack_dir):
    for root, dirs, files in os.walk(pack_dir):
        dirs[:] = [d for d in dirs if d != ".git"]
        for f in files:
            if f.endswith(".py"):
                yield os.path.join(root, f)

def _read_text(path):
    try:
        return open(path, encoding="utf-8").read()
    except Exception:
        return None

def revert_drive_link_patch(pack_dir, log):
    """Restore the pristine file before a pull, so --ff-only doesn't refuse.
    Only touches files carrying OUR marker -- a hand edit is left alone."""
    if not os.path.isdir(os.path.join(pack_dir, ".git")):
        return
    for path in _pack_py_files(pack_dir):
        src = _read_text(path)
        if src is None or _LINK_MARKER not in src:
            continue
        rel = os.path.relpath(path, pack_dir)
        subprocess.run(["git", "-C", pack_dir, "checkout", "--", rel],
                       capture_output=True)
        log(f"   · reverted Drive link patch on {rel} before pull")

def apply_drive_link_patch(log, packs=None):
    """Rewrite os.link( -> _link_or_copy( in the packs that need it. Idempotent:
    a file already carrying the marker is skipped, so calling this on every launch
    costs one directory walk and nothing else."""
    done = []
    for name in (packs if packs is not None else DRIVE_LINK_PACKS):
        pack_dir = os.path.join(CN_DIR, name)
        if not os.path.isdir(pack_dir):
            continue
        for path in _pack_py_files(pack_dir):
            src = _read_text(path)
            if src is None or "os.link(" not in src or _LINK_MARKER in src:
                continue
            try:
                with open(path, "w", encoding="utf-8") as fh:
                    fh.write(src.replace("os.link(", _LINK_MARKER + "(") + _LINK_HELPER)
                done.append(os.path.relpath(path, CN_DIR))
            except Exception as e:
                log(f"   ⚠ Drive link patch failed on {path}: {e}")
    if done:
        log("▸ Drive hardlink patch applied → " + ", ".join(done))
    return done

def install_all_reqs(cfg, log, force=False):
    """Install requirements.txt for every enabled pack in ONE pip pass → Drive deps.
    Persisted, so this is a catch-all for a fresh setup or a newly added node — NOT a
    per-session step. If the Drive folder is already populated it no-ops instantly
    unless Force is set (which adds --upgrade to actually refresh)."""
    if not force and _pydeps_has_content():
        log("✔ Drive deps already populated — skipping (tick Force to reinstall/refresh).")
        return
    packs = [p for p in cfg["node_packs"] if p.get("enabled", True) and p.get("name")]
    req_files = [os.path.join(CN_DIR, p["name"], "requirements.txt") for p in packs]
    req_files = [r for r in req_files if os.path.isfile(r)]
    if not req_files:
        log("No requirements.txt files found among enabled packs."); return
    log(f"{'Force: ' if force else ''}Installing {len(req_files)} requirements file(s) → Drive deps, one pass…")
    cmd = PIP + ["install", "--cache-dir", PIP_CACHE, "--target", PY_DEPS] + (["--upgrade"] if force else [])
    for r in req_files:
        cmd += ["-r", r]
    if _run(cmd, log, extra_env=_pydeps_env()) != 0:
        # one bad/conflicting file sinks the combined pass — isolate per-pack so the
        # rest still install, and the culprit is obvious in the log.
        log("⚠ combined pass failed — retrying per-pack to isolate the culprit…")
        per = PIP + ["install", "--cache-dir", PIP_CACHE, "--target", PY_DEPS] + (["--upgrade"] if force else [])
        for r in req_files:
            log(f"▸ {os.path.basename(os.path.dirname(r))}")
            _run(per + ["-r", r], log, extra_env=_pydeps_env())
    log("✔ Requirements pass complete.")

# ---- 03 Extra pip -----------------------------------------------------------
def install_extra_pip(text, log, force=False):
    import shlex
    pkgs = shlex.split(text)          # respects quotes like "kornia==0.7.3"
    if not pkgs:
        log("⚠ Nothing to install."); return
    if not force:
        pkgs = [p for p in pkgs if not _dist_present(p)]   # only what's genuinely missing
        if not pkgs:
            log("✔ All listed packages already present — nothing to do (tick Force to reinstall).")
            return
        log(f"▸ installing {len(pkgs)} missing package(s) → Drive deps")
    else:
        log(f"▸ Force: (re)installing {len(pkgs)} package(s) → Drive deps")
    # --upgrade ALWAYS, not only on Force. With --target, pip SKIPS a package whose
    # directory already exists and still reports "Successfully installed" -- the only
    # hint is a WARNING ("Target directory ... already exists. Specify --upgrade to
    # force replacement."), which scrolls past in a long log. On 2026-12-21 that lie
    # cost a restart and a failed render: a SageAttention wheel read as installed
    # while the old files were still in place. PY_DEPS persists on Drive, so the
    # stale directory is permanent and the trap fires every session until forced.
    # only-if-needed is already pip's default strategy; naming it keeps a future pip
    # default from widening this into "upgrade every dependency in PY_DEPS".
    base = PIP + ["install", "--cache-dir", PIP_CACHE, "--target", PY_DEPS,
                  "--upgrade", "--upgrade-strategy", "only-if-needed"]
    if _run(base + pkgs, log, extra_env=_pydeps_env()) != 0:
        # one bad/unbuildable package (e.g. a typo or an abandoned project) fails the
        # whole batch — retry per-package so the good ones still land and the culprit
        # is named instead of silently taking everything down with it.
        log("⚠ batch failed — installing one-by-one to isolate the bad package…")
        failed = []
        for p in pkgs:
            log(f"▸ {p}")
            if _run(base + [p], log, extra_env=_pydeps_env()) != 0:
                failed.append(p)
        if failed:
            log("✗ could not install: " + ", ".join(failed))
    log("✔ Done.")

# ---- 04 Models --------------------------------------------------------------
# The subfolders a model can land in, as ComfyUI names them (no "models/" prefix —
# the Add-model field takes these bare, normalize_model_folder() puts the prefix back).
MODEL_DIRS = [f.split("/", 1)[1] for f in REQUIRED_FOLDERS if f.startswith("models/")]
NON_MODEL_ROOTS = {"custom_nodes", "input", "output", "temp", "user", "my_workflows"}

def normalize_model_folder(raw):
    """'loras' → 'models/loras'. A bare name is a MODEL folder — that's the whole
    point of the field — so anything that isn't already rooted at models/ or at one
    of the non-model Drive roots gets the prefix. Without this, typing 'loras' saved
    to MyDrive/ComfyUI/loras/, a sibling of models/ that ComfyUI never reads: the
    download succeeds, the row flips to 'present', and the model is simply invisible."""
    f = raw.strip().strip("/").replace("\\", "/")
    if not f:
        return "models/checkpoints"
    root = f.split("/", 1)[0]
    return f if root == "models" or root in NON_MODEL_ROOTS else "models/" + f

def model_present(m):
    return os.path.exists(os.path.join(GDRIVE_BASE, m["folder"], m["file"]))

def download_models(cfg, log):
    sel = [m for m in cfg["models"] if not model_present(m) and m.get("enabled", True)]
    if not sel:
        log("Nothing to download — all present."); return
    for m in sel:
        dest_dir = os.path.join(GDRIVE_BASE, m["folder"])
        os.makedirs(dest_dir, exist_ok=True)
        fpath = os.path.join(dest_dir, m["file"])
        log(f"▸ {m['file']}")
        with timed(f"download {m['file']} (wget, single stream)", log):
            rc = _run(["wget", "--progress=dot:giga", "-O", fpath, m["url"]], log)
        if rc == 0 and os.path.getsize(fpath) > 0:
            log("   · saved to Drive")
        else:
            log("   ✗ download failed")
            if os.path.exists(fpath) and os.path.getsize(fpath) == 0:
                os.remove(fpath)   # don't leave a 0-byte file that masks the missing model
    log("✔ Models ready.")
    timing_summary(log, note="models")

# ---- cold-start pre-warm ----------------------------------------------------
# THE fix for a 33-minute cold start, and the reason it is a pre-warm rather than
# a copy to local disk: measured 2026-12-17, the SAME files on the SAME Drive
# mount import in 9.7s warm and 1964.8s cold. was-node-suite reports its own
# `749 nodes from 731 modules` as 684538 ms cold and 2496 ms warm -- 937 ms per
# module against 3.4 ms. Nothing has to MOVE for that cost to vanish; the bytes
# only have to arrive once. See docs/colab-cold-start.md for the full table.
#
# The cost is per-file LATENCY, not bandwidth, which is the whole reason
# concurrency helps: ComfyUI's imports pay the round trip 731 times IN A ROW.
# The directory walk is parallel too, deliberately -- a serial os.walk over Drive
# is itself thousands of round trips and would hand back much of the win.
PREWARM_ENABLED = True
# 256, not 64. Measured 2026-12-17 with 64: 40950 files in 600s = 68 files/s, or
# 1.07 files/s PER WORKER -- exactly the ~0.94s/file latency a serial cold import
# pays. 64 workers bought almost exactly 64x, so Drive is NOT throttling and the
# rate scales with concurrency. That run hit the cap with work left, boot still
# took 16m, and the packs it HAD reached were instant (Pixaroma 92.6s -> 0.3s,
# AnimaFlow 52.3s -> 0.2s) while the ones it hadn't were not (WAS 1338s -> 506s).
# The fix is finishing, not warming differently.
PREWARM_WORKERS = 256
PREWARM_TIMEOUT_S = 900          # never let a warm-up outlast the boot it speeds up
PREWARM_MAX_FILE_BYTES = 64 << 20   # skip model weights; imports never read those
# Two groups, and the second was MISSING until 2026-12-17.
#
# Python side: what the import machinery opens.
#
# Web side: ComfyUI serves every custom node's web/ directory straight off the
# custom_nodes symlink -- i.e. off Drive -- so the BROWSER pays the same cold
# per-file latency the imports used to. These were excluded at first, on the
# reasoning that web assets are "served later, on demand, so warming them buys
# nothing for boot". That was true of boot and wrong about the product: the
# server reached :8188 in minutes while the UI took ~12 minutes and 98 MB to
# load, with individual .mjs files showing 7.3 MINUTES in the network panel and
# dozens still pending. A fast boot to an unusable page is not a fast start.
#
# Scripts, styles, markup and fonts only -- those are what the panel showed
# blocked. Images are deliberately still out: they load after the module graph,
# they do not block interactivity, and node packs carry doc/gallery images that
# would bloat the warm-up for no gain. Revisit only if a network panel says so.
#
# Known limit: files inside *.dist-info / *.egg-info have NO extension
# (METADATA, RECORD, WHEEL), so package metadata is not warmed. Plain imports
# don't read it; entry-point lookups do. Left out until a measurement says it
# matters, rather than guessed at.
PREWARM_EXTENSIONS = {".py", ".pyc", ".so", ".pyd", ".json", ".yaml", ".yml",
                      ".toml", ".cfg", ".ini", ".txt", ".pth",
                      ".js", ".mjs", ".css", ".html", ".svg", ".woff", ".woff2"}
PREWARM_SKIP_DIRS = {".git", "node_modules", ".github", ".ipynb_checkpoints"}
# Which Drive roots to warm, IN ORDER (see prewarm_drive: each is finished before
# the next starts, so earlier entries win under the cap).
#
# Measured 2026-12-17 with 256 workers, both roots warmed to completion:
#   custom_nodes   1995 files,   40 MB,  16s
#   py_deps       39231 files, 1402 MB, 270s   <- 94% of the time, 95% of the files
# Boot afterwards was 3m24s, down from ~33 min.
#
# py_deps is therefore the obvious next question, and it is genuinely open: it
# costs 270s to warm, and it clearly BUYS something (ComfyUI-RMBG, which pulls
# hydra/omegaconf from there, went 233s cold -> 122s half-warm -> 32s fully warm).
# SETTLED 2026-12-17 by running it both ways. Warming py_deps is worth it, and
# not marginally -- dropping it was 2.25x WORSE overall:
#
#              py_deps warmed    py_deps cold
#   pre-warm        286s             17.3s
#   boot            204s            1086s   (18m 06s)
#   TOTAL           490s            1103s
#
# The 270s of warming buys back roughly 880s of boot. Per pack, warm -> cold:
# Impact-Pack 0.7s -> 184.4s (x263), Crystools 6.1s -> 42.3s, RMBG 32.4s ->
# 108.4s. Do not "optimise" py_deps out of this list again without re-running
# that comparison; the intuition that 39000 files must be wasteful is wrong,
# because the ones that matter are impossible to pick out ahead of time.
#
# The same table is also why ComfyUI-Manager is NOT a Drive problem: it was
# 69.9s warm and 73.6s cold, flat, while everything around it moved by 10-260x.
# Its cost is network and pip (five registry JSONs plus a pip install at
# prestartup, every boot) and no amount of pre-warming will touch it.
PREWARM_PATHS = [CN_DIR, PY_DEPS]   # both: see the measured comparison above
# A dict, not a bare bool, so `sync_packs` can clear it without a global statement.
_PREWARM_DONE = {}

def prewarm_drive(paths, log, workers=PREWARM_WORKERS, timeout=PREWARM_TIMEOUT_S):
    """Read every import-relevant file under `paths` once, concurrently, so the
    imports that follow hit a warm cache instead of a cold Drive round trip.

    `paths` is warmed IN ORDER, each to completion, and the order is load-bearing:
    custom_nodes before py_deps, so that if the cap does cut the warm-up short it
    is the less critical root that loses. The first capped run proved why -- the
    packs it reached imported instantly and the ones it didn't still cost minutes.

    Reads and discards; changes nothing on disk. Never raises -- a pre-warm that
    fails must cost time and nothing else. Returns a stats dict (used by tests).
    """
    import concurrent.futures, threading
    totals = {"dirs": 0, "files": 0, "bytes": 0, "errors": 0, "timed_out": False}
    lock = threading.Lock()
    stop = threading.Event()
    pool = concurrent.futures.ThreadPoolExecutor(max_workers=workers)
    deadline = time.monotonic() + timeout

    def warm_root(root):
        done = threading.Event()
        state = {"outstanding": 0, "dirs": 0, "files": 0, "bytes": 0, "errors": 0}

        def submit(fn, arg):
            # Counted BEFORE the task is queued and decremented in its own
            # `finally` AFTER it has queued its children, so `outstanding` cannot
            # hit zero while work remains and `done` is never set early.
            with lock:
                state["outstanding"] += 1
            def run():
                try:
                    if not stop.is_set():
                        fn(arg)
                except Exception:
                    with lock:
                        state["errors"] += 1
                finally:
                    with lock:
                        state["outstanding"] -= 1
                        if state["outstanding"] == 0:
                            done.set()
            pool.submit(run)

        def read_file(path):
            try:
                with open(path, "rb") as f:
                    n = 0
                    while not stop.is_set():
                        chunk = f.read(1 << 20)
                        if not chunk:
                            break
                        n += len(chunk)
                with lock:
                    state["files"] += 1
                    state["bytes"] += n
            except OSError:
                with lock:
                    state["errors"] += 1

        def walk_dir(d):
            try:
                entries = list(os.scandir(d))
            except OSError:
                with lock:
                    state["errors"] += 1
                return
            with lock:
                state["dirs"] += 1
            for e in entries:
                if stop.is_set():
                    return
                try:
                    if e.is_dir(follow_symlinks=False):
                        if e.name not in PREWARM_SKIP_DIRS:
                            submit(walk_dir, e.path)
                    elif e.is_file(follow_symlinks=False):
                        if os.path.splitext(e.name)[1].lower() in PREWARM_EXTENSIONS:
                            try:
                                if e.stat(follow_symlinks=False).st_size <= PREWARM_MAX_FILE_BYTES:
                                    submit(read_file, e.path)
                            except OSError:
                                with lock:
                                    state["errors"] += 1
                except OSError:
                    with lock:
                        state["errors"] += 1

        t0 = time.monotonic()
        submit(walk_dir, root)
        remaining = deadline - time.monotonic()
        if remaining <= 0 or not done.wait(timeout=remaining):
            stop.set()
            totals["timed_out"] = True
        dt = max(time.monotonic() - t0, 1e-6)
        for k in ("dirs", "files", "bytes", "errors"):
            totals[k] += state[k]
        log(f"   \u00b7 {os.path.basename(root.rstrip('/')) or root}: "
            f"{state['files']} files, {state['bytes'] / (1 << 20):.0f} MB in {dt:.0f}s "
            f"({state['files'] / dt:.0f} files/s)"
            + (f", {state['errors']} unreadable" if state["errors"] else "")
            + (" \u2014 CUT SHORT" if totals["timed_out"] else ""))

    roots = [r for r in paths if r and os.path.isdir(r)]
    if not roots:
        log("   \u00b7 nothing to pre-warm")
        pool.shutdown(wait=False)
        return totals
    t0 = time.monotonic()
    for root in roots:
        if stop.is_set():
            log(f"   \u00b7 {os.path.basename(root.rstrip('/'))}: skipped, out of budget")
            continue
        warm_root(root)
    pool.shutdown(wait=False)
    dt = max(time.monotonic() - t0, 1e-6)
    if totals["timed_out"]:
        log(f"   \u26a0 pre-warm hit its {timeout}s cap \u2014 launching with what is cached. "
            f"Boot will still pay full price for whatever was missed; raise "
            f"PREWARM_WORKERS (the rate scales with it) or drop unused packs.")
    log(f"   \u00b7 total: {totals['files']} files in {totals['dirs']} dirs \u00b7 "
        f"{totals['bytes'] / (1 << 20):.0f} MB \u00b7 {totals['files'] / dt:.0f} files/s")
    return totals

# ---- 05 Launch & tunnel -----------------------------------------------------
COMFY_PROC = None
TUNNEL = None

def comfy_running():
    return COMFY_PROC is not None and COMFY_PROC.poll() is None

def _port_open(port=8188, host="127.0.0.1"):
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.settimeout(1)
        return s.connect_ex((host, port)) == 0

def _orphan_comfy_pids():
    """PIDs of ComfyUI servers this runtime has lost its handle on.

    Scans /proc directly — no psutil/lsof/fuser, none of which are guaranteed on a
    Colab image. Matches `main.py` processes whose cwd is COMFY_PATH (precise) or
    whose argv carries our port (covers a cwd we can't read). Skips our own PID."""
    me, pids = os.getpid(), []
    for entry in os.listdir("/proc"):
        if not entry.isdigit() or int(entry) == me:
            continue
        try:
            with open(f"/proc/{entry}/cmdline", "rb") as f:
                cmd = f.read().decode("utf-8", "replace").replace("\x00", " ")
        except Exception:
            continue                     # process exited mid-scan, or not ours to read
        if "main.py" not in cmd:
            continue
        try:
            cwd = os.readlink(f"/proc/{entry}/cwd")
        except Exception:
            cwd = ""
        if cwd == COMFY_PATH or "8188" in cmd:
            pids.append(int(entry))
    return pids

def _kill_orphan_comfy(log):
    """Reap ComfyUI servers left holding :8188 by an earlier Launch.

    Needed because comfy_running() only knows about COMFY_PROC in THIS runtime —
    re-running the backend cell resets it to None while the server keeps running, so
    Stop turns into a no-op and the next Launch dies on "Port 8188 is already in
    use". Each server was started with start_new_session, so pgid == pid."""
    pids = _orphan_comfy_pids()
    if not pids:
        log("   ⚠ :8188 is held by something that isn't a ComfyUI main.py — "
            "use --port, or restart the runtime.")
        return False
    for pid in pids:
        log(f"   · killing orphaned ComfyUI pid {pid}")
        for sig in (signal.SIGTERM, signal.SIGKILL):
            try:
                os.killpg(os.getpgid(pid), sig)
            except Exception:
                try: os.kill(pid, sig)
                except Exception: pass
            for _ in range(20):          # up to 10s per signal for the port to free
                if not _port_open():
                    log("   · :8188 free")
                    return True
                time.sleep(0.5)
    freed = not _port_open()
    log("   · :8188 free" if freed else "   ⚠ :8188 still bound after SIGKILL")
    return freed

def launch_comfy(token, log, set_status, set_url, frontend="", ngx_unsigned=False):
    """Start ComfyUI and wait (SYNCHRONOUSLY) until :8188 answers, then open the
    tunnel. Synchronous on purpose: in Colab, log lines only stream to the browser
    during blocking main-thread execution — an asyncio/thread waiter would run
    outside that context and the live log would freeze. Cost: the panel is busy for
    the duration of the boot (can't click Stop mid-boot); that's the Colab trade-off,
    and streaming the boot log is worth more here. 30-min deadline covers a cold
    start of a big node set (~13 min); on timeout we leave it running (never lock
    out Stop) rather than dropping to a dead 'error' state -- and a later Launch
    will attach a tunnel to it (see `ensure_tunnel`) instead of needing a restart."""
    global COMFY_PROC, TUNNEL
    if comfy_running():
        log("Already running.")
        if _port_open(8188):
            # The whole point of the split above: attach a tunnel to the server
            # that is already up, rather than returning and stranding it.
            ensure_tunnel(token, log, set_url)
            set_status("running")
        else:
            log("  (process alive but :8188 isn't answering yet — still booting)")
        return
    # Pre-flight: comfy_running() only sees OUR handle, so a server orphaned by a
    # previous Launch (or by re-running the backend cell) is invisible to it and would
    # make ComfyUI exit on "Port 8188 is already in use". Clear it before starting.
    if _port_open():
        log("▸ :8188 already bound — no process handle here, looking for an orphan…")
        if not _kill_orphan_comfy(log):
            log("✗ cannot start: :8188 is still in use.")
            set_status("error"); return
    set_status("starting")
    # Started BEFORE the pre-warm so the two overlap: network + local disk for
    # this, Drive FUSE for that. Collected just before ComfyUI starts, below.
    media_job = start_template_media_install(log)
    if PREWARM_ENABLED and not _PREWARM_DONE.get("done"):
        # Once per runtime: a second Launch finds the cache already warm, and
        # re-reading gigabytes to prove it would be pure cost. `sync_packs` clears
        # this so a newly added pack still gets warmed.
        log("▸ pre-warming Drive: " + ", ".join(
            os.path.basename(x.rstrip("/")) or x for x in PREWARM_PATHS) + "…")
        with timed("pre-warm Drive cache", log):
            prewarm_drive(PREWARM_PATHS, log)
        _PREWARM_DONE["done"] = True
    # Must land before ComfyUI starts: the server freezes its template asset map
    # at startup, so anything installed after this point isn't served.
    finish_template_media_install(media_job, log)
    # Cheap (one directory walk) and idempotent, so it runs on every launch rather
    # than only after a pack sync -- a session that skips Sync still gets the fix.
    apply_drive_link_patch(log)
    log("▸ starting ComfyUI…")
    # -u + PYTHONUNBUFFERED so ComfyUI flushes to the log file promptly.
    # No PYTHONPATH on purpose: ComfyUI picks up PY_DEPS via the .pth file, which
    # APPENDS it, so Colab's CUDA-matched base numpy/protobuf/torch win.
    logf = open(LOG_PATH, "w")
    argv = [sys.executable, "-u", "main.py", "--listen", "0.0.0.0", "--port", "8188",
            "--cuda-device", "0", "--enable-cors-header", "*"]
    if frontend:
        # owner/repo@version — ComfyUI fetches this build from GitHub releases at boot
        # (needs network; it caches under ComfyUI/web_custom_versions afterwards). An
        # unknown version makes ComfyUI exit early, which shows up as "exited early".
        argv += ["--front-end-version", frontend]
        log(f"   · frontend override: {frontend}")
    # Timed by hand rather than with `timed`: the readiness wait below is a loop
    # with three exits (ready / exited early / 30-min timeout), and each one wants
    # its own label. A context manager would collapse them into one number.
    _boot_t0 = time.monotonic()
    env = dict(os.environ, PYTHONUNBUFFERED="1")
    if ngx_unsigned:
        # NVIDIA's NGX core verifies a signature embedded in each feature snippet
        # before loading it. The snippets inside the nvidia-vfx wheel fail that check
        # on Linux -- auditwheel/patchelf rewrite ELF RPATHs when the wheel is built,
        # which changes the bytes the signature covers -- so every Maxine effect dies
        # with NvVFX_Load ... code -14 (NVCV_ERR_FEATURENOTFOUND), a message that
        # points at a missing feature rather than a rejected one. Verified on an L4,
        # driver 580.82.07, nvidia-vfx 0.2.1.0: -14 without this, loads with it.
        # Documented by NVIDIA in README/ngx.html, "Configuring the NGX Signed Load
        # Mechanism". OFF by default on purpose -- it disables a real integrity check
        # for the whole ComfyUI process, so it stays an explicit opt-in.
        env["__NV_SIGNED_LOAD_CHECK"] = "none"
        log("   · NGX signed-load check DISABLED (RTX VSR / nvidia-vfx)")
    COMFY_PROC = subprocess.Popen(
        argv,
        cwd=COMFY_PATH, stdout=logf, stderr=subprocess.STDOUT,
        env=env,
        start_new_session=True)   # own process group → Stop can kill it + any children cleanly

    ready = False
    deadline = time.time() + 1800          # 30-min cap for a cold big-node-set boot
    next_check = 0.0
    with open(LOG_PATH) as reader:
        while time.time() < deadline:
            line = reader.readline()
            if line:
                log(line.rstrip())          # streams live (blocking main-thread execution)
            else:
                if COMFY_PROC.poll() is not None:
                    for rest in reader:
                        log(rest.rstrip())
                    _TIMINGS.append(("ComfyUI boot (exited early)", time.monotonic() - _boot_t0))
                    log("✗ ComfyUI exited early — see § Server log.")
                    report_node_import_times(log)
                    timing_summary(log, note="launch-failed")
                    set_status("error"); return
                time.sleep(0.3)
            now = time.time()
            if now >= next_check:
                next_check = now + 2
                if _port_open(8188):
                    ready = True; break
    if not ready and _port_open(8188):
        # It crossed the deadline while still coming up fine. One last look costs
        # nothing and saves a 30-minute restart.
        ready = True
        log("  :8188 answered right at the deadline — continuing rather than giving up")
    if not ready:
        _TIMINGS.append(("ComfyUI boot (timed out at 30 min)", time.monotonic() - _boot_t0))
        report_node_import_times(log)
        timing_summary(log, note="launch-timeout")
        log("⚠ :8188 not up after 30 min — leaving ComfyUI running (Stop enabled). "
            "Check § Server log. If it comes up on its own, press Launch again: that "
            "now attaches a tunnel to the running server instead of restarting it.")
        set_status("running" if comfy_running() else "error")
        return
    _boot_dt = time.monotonic() - _boot_t0
    _TIMINGS.append(("ComfyUI boot → :8188 (imports nodes from Drive)", _boot_dt))
    log(f"  server up on :8188  ⏱ {_fmt_dur(_boot_dt)}")
    report_node_import_times(log)

    ensure_tunnel(token, log, set_url)
    timing_summary(log, note="launch")
    set_status("running")


def ensure_tunnel(token, log, set_url):
    """Open a pinggy tunnel to :8188.

    Split out of `launch_comfy` so an ALREADY-RUNNING server can still be given
    one. It used to live inline, AFTER the readiness wait and after the early
    `if comfy_running(): return` -- so a boot that outran the launcher's deadline
    (measured 2026-12-17: a 33-minute cold start against a 30-minute deadline)
    left a perfectly good server on :8188 with no tunnel and no way to attach one.
    Pressing Launch just said "Already running." and returned, above this code.
    The only way out was Stop and another full boot.
    """
    global TUNNEL
    try:
        import pinggy
    except Exception:
        log("  installing pinggy…")
        _run(PIP + ["install", "pinggy"], log)
        import pinggy
    try:
        _kill_tunnel(log)          # close any leftover tunnel so the new one isn't rejected
        log("▸ opening pinggy tunnel…")
        # force=True is REQUIRED on Colab, not just nice-to-have: _kill_tunnel only knows
        # about TUNNEL in THIS runtime. When a runtime dies (timeout, crash, "Manage
        # sessions" kill) the tunnel is never closed client-side, yet pinggy's edge still
        # counts it as active — so the next Launch is refused with "A tunnel with the same
        # token (…) is already active". force tells pinggy to drop that stale tunnel first.
        # Safe here because one token serves one Colab session; it WOULD kick a tunnel
        # using the same token elsewhere. Older pinggy builds lack the kwarg, so fall back.
        try:
            TUNNEL = pinggy.start_tunnel(forwardto="localhost:8188",
                                         token=token or "", force=True)
        except TypeError:
            log("  (pinggy build has no force= — retrying without it)")
            TUNNEL = pinggy.start_tunnel(forwardto="localhost:8188", token=token or "")
        urls = None
        for _ in range(20):                     # urls may populate a moment later
            urls = getattr(TUNNEL, "urls", None)
            if urls:
                break
            time.sleep(0.5)
        if urls:
            log(f"✔ tunnel: {urls}")
            set_url(urls)
        else:
            log("⚠ tunnel started but reported no URL yet.")
    except Exception as e:
        log(f"✗ tunnel failed: {e}")
        if "already active" in str(e):
            log("  → a stale tunnel still holds this token. Close it under Active Tunnels "
                "at https://dashboard.pinggy.io, or clear the token field to get a free "
                "random URL for this session.")

def _kill_tunnel(log):
    global TUNNEL
    if TUNNEL is None:
        return
    log("▸ closing pinggy tunnel…")
    done = False
    for m in ("stop", "close"):                 # API name varies by version
        fn = getattr(TUNNEL, m, None)
        if callable(fn):
            try:
                fn(); log(f"  tunnel.{m}() ✔"); done = True
            except Exception as e:
                log(f"  tunnel.{m}() error: {e}")
    if not done:
        log("  ⚠ no stop/close method found on tunnel object")
    TUNNEL = None

def _kill_comfy(log):
    global COMFY_PROC
    if comfy_running():
        log("▸ stopping ComfyUI…")
        try:                                    # kill the whole process group
            os.killpg(os.getpgid(COMFY_PROC.pid), signal.SIGTERM)
        except Exception:
            COMFY_PROC.terminate()
        try:
            COMFY_PROC.wait(timeout=10)
        except Exception:
            try: os.killpg(os.getpgid(COMFY_PROC.pid), signal.SIGKILL)
            except Exception: COMFY_PROC.kill()
    COMFY_PROC = None

def stop_comfy(log, set_status, set_url):
    _kill_tunnel(log)                           # tunnel first, so it can't outlive the server
    _kill_comfy(log)
    set_url(None)
    set_status("stopped")
    log("■ stopped.")

# ---- 06 Server log ----------------------------------------------------------
def tail_log(n=40):
    if not os.path.exists(LOG_PATH):
        return "(no log yet)"
    with open(LOG_PATH) as f:
        return "".join(f.readlines()[-n:]) or "(empty)"

print("Backend ready. Run the control panel cell below. ⬇️")
```

<a id="cell-3"></a>

## Cell 3 — Control panel

Sections inside this cell:

- `01 Environment`
- `02 Node packs`
- `03 Extra pip`
- `04 Models`
- `05 Launch & tunnel`
- `06 Server log`
- `07 Config`
- `assemble`

```python
#@title 🎛️ ComfyUI Control Panel { display-mode: "form" }
import ipywidgets as widgets
from IPython.display import display

cfg = load_config()
_guard = {"on": False}   # re-entrancy guard for select-all observers

def ui_save():
    save_config(cfg)
    cfg_view.value = json.dumps(cfg, indent=2)
    saved_tag.value = "<span style='color:#4ade80;font-family:monospace'>saved ✓</span>"

import html as _html, time as _time, re as _re

_ANSI = _re.compile(r"\x1b\[[0-9;]*[A-Za-z]")   # strip terminal color/escape codes

class LogBox:
    """A live log console backed by an HTML widget. Updating .value syncs
    reliably from background threads in Colab (unlike ipywidgets.Output, which
    silently drops thread output). Newest line stays pinned to the bottom via a
    column-reverse flex container. Call it like a function: log('some line')."""
    def __init__(self, max_lines=500):
        self.w = widgets.HTML(layout=widgets.Layout(width="100%"))
        self.buf, self.max, self._last = [], max_lines, 0.0
        self._render()
    def _cls(self, s):
        if "✔" in s: return "ok"
        if "✗" in s: return "bad"
        if "⚠" in s or "■" in s: return "warn"
        if s.startswith("▸"): return "head"
        return ""
    def _render(self):
        if not self.buf:
            self.w.value = "<div class='cc-log'><div class='dim'>— idle —</div></div>"
            return
        rows = "".join(f"<div class='{c}'>{t or '&nbsp;'}</div>"
                       for t, c in reversed(self.buf))   # newest first → shows at bottom
        self.w.value = f"<div class='cc-log'>{rows}</div>"
    def __call__(self, msg=""):
        s = _ANSI.sub("", str(msg))            # drop ANSI color codes (the [32m…[0m noise)
        self.buf.append((_html.escape(s), self._cls(s)))
        if len(self.buf) > self.max:
            self.buf = self.buf[-self.max:]
        now = _time.time()
        if self._cls(s) or now - self._last > 0.15:   # throttle chatter, always flush markers
            self._last = now
            self._render()
    def clear(self):
        self.buf = []
        self._render()
    def flush(self):
        self._last = _time.time()
        self._render()

def bg(btn, busy_label, fn):
    """Run fn synchronously on the main kernel thread. This is deliberate:
    in Colab, widget .value updates only flush to the browser when they happen
    on the main thread — updates from a background thread queue up and never
    render until the next interaction. So logs would appear frozen. Running
    here keeps the panel busy during the action, but the log streams live."""
    old = btn.description
    btn.disabled, btn.description = True, busy_label
    try:
        fn()
    except Exception as e:
        print("error:", e)
    finally:
        btn.disabled, btn.description = False, old

# ---------- 01 Environment ----------
comfy_src = widgets.RadioButtons(
    options=[("master — latest commits", "master"), ("pinned tag / sha", "pin")],
    value=cfg["settings"].get("comfy_ref_mode", "master"), description="ComfyUI:",
    style={"description_width": "initial"})
comfy_ref = widgets.Text(value=cfg["settings"].get("comfy_ref", "v0.28.3"),
                         placeholder="v0.28.3", description="ref:",
                         layout={"width": "230px"},
                         disabled=cfg["settings"].get("comfy_ref_mode", "master") != "pin")
env_force = widgets.Checkbox(value=cfg["settings"]["env_force_reqs"],
                             description="Force-reinstall ComfyUI requirements", indent=False)
env_btn   = widgets.Button(description="Bootstrap / Update", button_style="primary", icon="rocket")
env_log   = LogBox()

def _comfy_src_change(c):
    cfg["settings"]["comfy_ref_mode"] = c["new"]
    comfy_ref.disabled = c["new"] != "pin"
    ui_save()
def _comfy_ref_change(c): cfg["settings"]["comfy_ref"] = c["new"].strip(); ui_save()
comfy_src.observe(_comfy_src_change, names="value")
comfy_ref.observe(_comfy_ref_change, names="value")

def _wanted_ref():
    """"" = track master · otherwise the pinned tag/sha."""
    return comfy_ref.value.strip() if comfy_src.value == "pin" else ""

def _env_force_change(c): cfg["settings"]["env_force_reqs"] = c["new"]; ui_save()
env_force.observe(_env_force_change, names="value")
env_btn.on_click(lambda _: bg(env_btn, "Bootstrapping…",
                              lambda: (env_log.clear(),
                                       bootstrap_env(env_force.value, env_log, _wanted_ref()))))
sec_env = widgets.VBox([
    widgets.HTML("<b>Clone/pull ComfyUI, install its requirements, symlink Drive, install Manager.</b>"),
    widgets.HBox([comfy_src, comfy_ref]),
    widgets.HTML("<small>Pin a tag when master regresses. Switching either way re-runs the "
                 "requirements install, since <code>requirements.txt</code> differs per ref.</small>"),
    env_force, env_btn, env_log.w])

# ---------- 02 Node packs ----------
packs_mode = widgets.RadioButtons(
    options=[("Pull & update", "pull"), ("Skip existing", "skip"), ("Force reinstall reqs", "force")],
    value=cfg["settings"]["packs_update_mode"], description="Update:",
    style={"description_width": "initial"})
def _mode_change(c): cfg["settings"]["packs_update_mode"] = c["new"]; ui_save()
packs_mode.observe(_mode_change, names="value")

packs_all  = widgets.Checkbox(value=True, description="Select all", indent=False)
# ^ description is rewritten by sync_all_cb() to carry the n/total count.
packs_box  = widgets.VBox()
packs_custom = widgets.Text(placeholder="+ custom repo URL  (https://github.com/…/repo.git)",
                            layout={"flex": "1"})
packs_add  = widgets.Button(description="Add", icon="plus")
packs_btn  = widgets.Button(description="Sync & Install", button_style="primary", icon="download")
reqs_btn   = widgets.Button(description="Install all requirements", icon="cogs",
                            tooltip="Install every enabled pack's requirements into the "
                                    "Drive deps folder — persists, so run once (or after "
                                    "adding a node), not every session.")
reqs_force = widgets.Checkbox(value=False, description="Force", indent=False,
                             layout={"width": "90px"})
packs_log  = LogBox()

def build_packs():
    rows = []
    for i, p in enumerate(cfg["node_packs"]):
        cb = widgets.Checkbox(value=p.get("enabled", True),
                              description=p["name"], indent=False,
                              layout={"flex": "1", "min_width": "0", "margin": "0"})
        rm = widgets.Button(description="✕", tooltip="remove",
                            layout={"width": "28px", "height": "28px"})
        rm.add_class("cc-rm")
        def on_toggle(c, idx=i):
            if _guard["on"]: return
            cfg["node_packs"][idx]["enabled"] = c["new"]; ui_save(); sync_all_cb()
        def on_remove(_, idx=i):
            del cfg["node_packs"][idx]; ui_save(); build_packs()
        cb.observe(on_toggle, names="value")
        rm.on_click(on_remove)
        row = widgets.HBox([cb, rm], layout={"width": "auto", "align_items": "center"})
        row.add_class("cc-row")
        rows.append(row)
    # two-column grid so the long pack list isn't one tall column
    grid = widgets.GridBox(rows, layout=widgets.Layout(
        grid_template_columns="1fr 1fr", grid_gap="0 24px"))
    packs_box.children = (grid,)
    sync_all_cb()

def sync_all_cb():
    """Master checkbox is an ON/OFF SWITCH for the whole group -- NOT an
    "all are selected" indicator. It reads CHECKED whenever AT LEAST ONE pack is
    enabled, so unticking it ALWAYS flips the value and therefore always fires,
    clearing the list from any state.

    Why not mirror "all selected": in a partial state that would leave the box
    already unchecked, so the user's uncheck click would assign False to a value
    that is already False -- traitlets fires nothing on an unchanged assignment,
    so the click would be a silent no-op and the remaining packs would stay on.
    The n/total in the label carries the all-vs-partial distinction instead.

    DELIBERATE DIVERGENCE from the colab-launcher.html mock: there, a native DOM
    checkbox gets a true tri-state via `.indeterminate`, and a browser click always
    fires `change` regardless of the prior value -- so the mock has no dead-click to
    avoid. `ipywidgets.Checkbox` has no indeterminate trait, so this count-in-label
    switch is the closest faithful equivalent. Don't "resync" the two by copying the
    mock's all()-based logic back here; that reintroduces the no-op click."""
    if _guard["on"]: return
    _guard["on"] = True
    vals = [p.get("enabled", True) for p in cfg["node_packs"]]
    n = sum(1 for v in vals if v)
    packs_all.value = n > 0
    packs_all.description = f"Select all  ({n}/{len(vals)})"
    _guard["on"] = False

def on_all(c):
    if _guard["on"]: return
    for p in cfg["node_packs"]:
        p["enabled"] = c["new"]
    ui_save(); build_packs()
packs_all.observe(on_all, names="value")

def on_pack_add(_):
    v = packs_custom.value.strip()
    if not v: return
    name = v.rstrip("/").replace(".git", "").split("/")[-1]
    if not name: return
    cfg["node_packs"].append({"name": name, "url": v, "enabled": True, "custom": True})
    packs_custom.value = ""; ui_save(); build_packs()
packs_add.on_click(on_pack_add)
packs_btn.on_click(lambda _: bg(packs_btn, "Syncing…",
                                lambda: (packs_log.clear(), sync_packs(cfg, packs_log))))
reqs_btn.on_click(lambda _: bg(reqs_btn, "Installing…",
                               lambda: (packs_log.clear(),
                                        install_all_reqs(cfg, packs_log, force=reqs_force.value))))
sec_packs = widgets.VBox([
    packs_mode, packs_all, packs_box,
    widgets.HBox([packs_custom, packs_add]),
    widgets.HBox([packs_btn, reqs_btn, reqs_force]), packs_log.w])

# ---------- 03 Extra pip ----------
pip_text = widgets.Textarea(value=cfg["extra_pip"], layout={"width": "100%", "height": "80px"})
pip_btn  = widgets.Button(description="Install", button_style="primary", icon="download")
pip_log  = LogBox()
pip_force = widgets.Checkbox(value=False, description="Force reinstall", indent=False)
def _pip_change(c): cfg["extra_pip"] = c["new"]; ui_save()
pip_text.observe(_pip_change, names="value")
pip_btn.on_click(lambda _: bg(pip_btn, "Installing…",
                              lambda: (pip_log.clear(),
                                       install_extra_pip(pip_text.value, pip_log, force=pip_force.value))))
sec_pip = widgets.VBox([widgets.HTML("<b>Free-form pip install → Drive deps (persists). "
                                     "Only missing packages install unless Force.</b>"),
                        pip_text, widgets.HBox([pip_btn, pip_force]), pip_log.w])

# ---------- 04 Models ----------
models_all = widgets.Checkbox(value=True, description="Select all missing", indent=False)
models_box = widgets.VBox()
# Bare subfolder name — "loras", not "models/loras". Combobox suggests the known ones
# while still accepting anything typed (ensure_option=False); it landed in ipywidgets
# 7.5 and Colab ships 7.7, but fall back to a plain Text rather than let a missing
# widget class blow up the whole panel cell.
_Combobox = getattr(widgets, "Combobox", None)
model_folder = (_Combobox(options=MODEL_DIRS, ensure_option=False,
                          placeholder="loras", layout={"width": "180px"})
                if _Combobox else widgets.Text(placeholder="loras", layout={"width": "180px"}))
model_file   = widgets.Text(placeholder="filename.safetensors", layout={"flex": "1"})
model_url    = widgets.Text(placeholder="https://…", layout={"flex": "1"})
model_add    = widgets.Button(description="Add model", icon="plus")
models_btn   = widgets.Button(description="Download selected", button_style="primary", icon="download")
models_log   = LogBox()

def build_models():
    groups = {}
    for i, m in enumerate(cfg["models"]):
        groups.setdefault(m["folder"], []).append((i, m))
    blocks = []
    for folder, items in groups.items():
        blocks.append(widgets.HTML(f"<code style='color:#888'>{folder}</code>"))
        for i, m in items:
            present = model_present(m)
            cb = widgets.Checkbox(value=(False if present else m.get("enabled", True)),
                                  description=m["file"], indent=False, disabled=present,
                                  layout={"flex": "1", "min_width": "0", "margin": "0"})
            tag = widgets.HTML(("<span style='color:#4ade80'>present</span>" if present
                                else "<span style='color:#fbbf24'>missing</span>"),
                               layout={"width": "70px"})
            rm = widgets.Button(description="✕", tooltip="remove",
                                layout={"width": "28px", "height": "28px"})
            rm.add_class("cc-rm")
            def on_toggle(c, idx=i):
                cfg["models"][idx]["enabled"] = c["new"]; ui_save()
            def on_remove(_, idx=i):
                del cfg["models"][idx]; ui_save(); build_models()
            cb.observe(on_toggle, names="value")
            rm.on_click(on_remove)
            row = widgets.HBox([cb, tag, rm], layout={"align_items": "center"})
            row.add_class("cc-row")
            blocks.append(row)
    models_box.children = tuple(blocks)

def on_models_all(c):
    for m in cfg["models"]:
        if not model_present(m):
            m["enabled"] = c["new"]
    ui_save(); build_models()
models_all.observe(on_models_all, names="value")

def on_model_add(_):
    file, url = model_file.value.strip(), model_url.value.strip()
    if not file or not url:
        models_log("⚠ Add needs both a filename and a URL.")
        return
    folder = normalize_model_folder(model_folder.value)
    cfg["models"].append({"folder": folder, "file": file, "url": url, "enabled": True, "custom": True})
    models_log(f"+ {folder}/{file}")   # echo the resolved path — the prefix was added for you
    model_folder.value = model_file.value = model_url.value = ""
    ui_save(); build_models()
model_add.on_click(on_model_add)

def _models_run():
    models_log.clear()
    download_models(cfg, models_log)
    build_models()   # refresh present/missing tags
models_btn.on_click(lambda _: bg(models_btn, "Downloading…", _models_run))
sec_models = widgets.VBox([
    models_all, models_box,
    widgets.HBox([model_folder, model_file]),
    widgets.HBox([model_url, model_add]), models_btn, models_log.w])

# ---------- 05 Launch & tunnel ----------
pinggy_token = widgets.Password(
    value=(cfg["tunnel"].get("pinggy_token", "") if cfg["tunnel"].get("remember_token", True) else ""),
    description="Pinggy token:", style={"description_width": "initial"}, layout={"width": "420px"})
pinggy_remember = widgets.Checkbox(value=cfg["tunnel"].get("remember_token", True),
                                   description="Remember token in config", indent=False)
launch_btn  = widgets.Button(description="Launch ComfyUI", button_style="success", icon="play")
restart_btn = widgets.Button(description="Restart", icon="refresh", disabled=True)
stop_btn    = widgets.Button(description="Stop", button_style="danger", icon="stop", disabled=True)
status_html = widgets.HTML()
url_html    = widgets.HTML("<i style='color:#888'>tunnel URL appears here once running…</i>")
launch_log  = LogBox()

def _token_change(c):
    if pinggy_remember.value:
        cfg["tunnel"]["pinggy_token"] = c["new"]; ui_save()
pinggy_token.observe(_token_change, names="value")
def _remember_change(c):
    cfg["tunnel"]["remember_token"] = c["new"]
    cfg["tunnel"]["pinggy_token"] = pinggy_token.value if c["new"] else ""
    ui_save()
pinggy_remember.observe(_remember_change, names="value")

_STATUS = {"stopped": ("#8b95a5", "STOPPED"), "starting": ("#fbbf24", "STARTING"),
           "running": ("#4ade80", "RUNNING"), "error": ("#f87171", "ERROR")}
def set_status(state):
    color, label = _STATUS[state]
    status_html.value = (
        f"<span style='font-family:ui-monospace,Menlo,monospace;font-size:12px;font-weight:700;"
        f"color:{color};border:1px solid {color}66;background:{color}14;"
        f"padding:5px 13px;border-radius:999px;letter-spacing:.03em'>● {label}</span>")
    active = state in ("starting", "running")   # 'starting' can last 10+ min for big node sets
    launch_btn.disabled = active
    stop_btn.disabled = not active              # allow Stop mid-boot to abort a slow start
    restart_btn.disabled = state != "running"
def set_url(urls):
    if urls:
        u = urls[0] if isinstance(urls, (list, tuple)) else urls
        url_html.value = f"open → <a href='{u}' target='_blank'>{u}</a>"
    else:
        url_html.value = "<i style='color:#888'>tunnel URL appears here once running…</i>"

fe_on  = widgets.Checkbox(value=cfg["settings"].get("frontend_override", False),
                          description="Override frontend version", indent=False,
                          layout={"width": "260px"})
fe_ver = widgets.Text(value=cfg["settings"].get("frontend_version",
                                                "Comfy-Org/ComfyUI_frontend@1.48.5"),
                      placeholder="Comfy-Org/ComfyUI_frontend@1.48.5",
                      layout={"width": "330px"},
                      disabled=not cfg["settings"].get("frontend_override", False))
# ⓘ click-to-open popover, so the long explanation costs one line instead of a
# paragraph. A native title= tooltip does NOT surface in Colab's output frame, so
# this uses the same trick as the card headers: inline onclick toggling a CSS class
# (browser-only, no kernel round-trip). Icon + popover live in ONE HTML widget —
# ipywidgets wraps each widget in its own div, so cross-widget DOM lookups are
# brittle. The popover is absolutely positioned to escape the 24px icon box; it
# opens downward because .cc-card has overflow:hidden and would clip upward.
fe_help = widgets.HTML(
    "<span class='cc-help' onclick=\"this.classList.toggle('open')\">&#9432;"
    "<span class='cc-pop'>"
    "<b>Off</b> — use the <code>comfyui-frontend-package</code> pinned by the checked-out "
    "ref's <code>requirements.txt</code>.<br>"
    "<b>On</b> — boot this frontend build instead (Restart to apply).<br><br>"
    "<b>Use this to go UP only.</b> ComfyUI reports <code>required_frontend_version</code> "
    "from the ref's own <code>requirements.txt</code>, so a LOWER frontend always trips "
    "&ldquo;Frontend version X is outdated&rdquo;. To run an older UI, pin the ref in "
    "<b>Environment</b> instead (<code>v0.28.3</code> &rArr; 1.45.21) and leave this off, so "
    "core and frontend move together.<br><br>"
    "1.47.10 filters <code>canvasOnly</code> widgets (seed's "
    "<code>control_after_generate</code>) out of subgraph promotion and the Parameters "
    "panel — PRs #12957/#13870/#13868, still true in 1.48.5.<br><br>"
    "<i>Unrelated:</i> a custom DOM widget with no backing input slot (Pixaroma Resolution) "
    "can never be promoted onto a subgraph in ANY version — not a pin issue."
    "</span></span>", layout={"width": "24px", "flex": "0 0 auto"})

ngx_on = widgets.Checkbox(value=cfg["settings"].get("ngx_unsigned_load", False),
                          description="Allow unsigned NGX", indent=False,
                          layout={"width": "260px"})
ngx_help = widgets.HTML(
    "<span class='cc-help' onclick=\"this.classList.toggle('open')\">&#9432;"
    "<span class='cc-pop'>"
    "Sets <code>__NV_SIGNED_LOAD_CHECK=none</code> for the ComfyUI process.<br><br>"
    "<b>Turn it on</b> if an RTX VSR / nvidia-vfx node fails with "
    "<code>NvVFX_Load failed … (code -14)</code>. The NGX core verifies a signature "
    "inside each feature library, and the ones shipped in the <code>nvidia-vfx</code> "
    "wheel fail it on Linux: building the wheel rewrites ELF RPATHs, which changes "
    "the bytes the signature covers. The files are authentic NVIDIA ones — confirmed "
    "by hash against a fresh download — they are just no longer byte-identical to "
    "what was signed.<br><br>"
    "<b>Cost:</b> it switches off that integrity check for the whole process, not "
    "just for nvvfx. Reasonable when the only NGX snippets present came from "
    "NVIDIA's own wheel; not something to leave on by habit.<br><br>"
    "Verified on L4 / driver 580.82.07 / nvidia-vfx 0.2.1.0 — <code>-14</code> "
    "without it, loads with it. Restart to apply."
    "</span></span>", layout={"width": "24px", "flex": "0 0 auto"})
def _ngx_change(c): cfg["settings"]["ngx_unsigned_load"] = c["new"]; ui_save()
ngx_on.observe(_ngx_change, names="value")

def _fe_on_change(c):
    cfg["settings"]["frontend_override"] = c["new"]
    fe_ver.disabled = not c["new"]
    ui_save()
def _fe_ver_change(c): cfg["settings"]["frontend_version"] = c["new"].strip(); ui_save()
fe_on.observe(_fe_on_change, names="value")
fe_ver.observe(_fe_ver_change, names="value")

def _wanted_frontend():
    """"" = use the ref's pinned comfyui-frontend-package · else owner/repo@version."""
    return fe_ver.value.strip() if fe_on.value else ""

# launch/restart are NOT wrapped in bg(): launch_comfy returns immediately (the wait
# runs as an async task), and set_status drives the button enable/disable states.
def _do_launch(_):
    launch_log.clear()
    launch_comfy(pinggy_token.value.strip(), launch_log, set_status, set_url,
                 _wanted_frontend(), ngx_on.value)
launch_btn.on_click(_do_launch)
stop_btn.on_click(lambda _: stop_comfy(launch_log, set_status, set_url))
def _restart(_):
    stop_comfy(launch_log, set_status, set_url)
    time.sleep(3)   # let port :8188 fully release before the new bind (blocking, like launch)
    launch_comfy(pinggy_token.value.strip(), launch_log, set_status, set_url,
                 _wanted_frontend(), ngx_on.value)
restart_btn.on_click(_restart)
set_status("running" if comfy_running() else "stopped")
sec_launch = widgets.VBox([
    pinggy_token, pinggy_remember,
    widgets.HBox([fe_on, fe_help, fe_ver]),
    widgets.HBox([ngx_on, ngx_help]),
    widgets.HBox([launch_btn, restart_btn, stop_btn]),
    url_html, launch_log.w])

# ---------- 06 Server log ----------
server_log = LogBox(max_lines=5000)
tail_n = widgets.BoundedIntText(value=int(cfg["settings"].get("tail_lines", 40)),
                                min=10, max=5000, step=10, description="Tail lines:",
                                style={"description_width": "initial"}, layout={"width": "170px"})
log_refresh = widgets.Button(description="Refresh", icon="refresh")

def _tail_change(c): cfg["settings"]["tail_lines"] = int(c["new"]); ui_save()
tail_n.observe(_tail_change, names="value")

# Synchronous refresh only. (A live "auto-tail" would need an asyncio/thread loop,
# whose widget updates don't flush in Colab — so it'd silently not update. Click
# Refresh to re-read the tail; the Launch console already streams the live boot.)
def _refresh_log(_):
    server_log.clear()
    for line in tail_log(tail_n.value).splitlines():
        server_log(line)
    server_log.flush()
log_refresh.on_click(_refresh_log)
sec_logs = widgets.VBox([widgets.HBox([tail_n, log_refresh]), server_log.w])

# ---------- 07 Config ----------
cfg_view  = widgets.Textarea(value=json.dumps(cfg, indent=2),
                             layout={"width": "100%", "height": "240px"}, disabled=True)
saved_tag = widgets.HTML("")
cfg_reset = widgets.Button(description="Reset to defaults", button_style="danger", icon="trash")
def _reset(_):
    global cfg
    if os.path.exists(CONFIG_PATH):
        os.remove(CONFIG_PATH)
    cfg = load_config(); save_config(cfg)
    # re-sync every control from fresh cfg
    packs_mode.value = cfg["settings"]["packs_update_mode"]
    env_force.value  = cfg["settings"]["env_force_reqs"]
    comfy_src.value  = cfg["settings"]["comfy_ref_mode"]
    comfy_ref.value  = cfg["settings"]["comfy_ref"]
    fe_on.value      = cfg["settings"]["frontend_override"]
    fe_ver.value     = cfg["settings"]["frontend_version"]
    ngx_on.value     = cfg["settings"].get("ngx_unsigned_load", False)
    pip_text.value   = cfg["extra_pip"]
    pinggy_remember.value = cfg["tunnel"]["remember_token"]
    pinggy_token.value    = cfg["tunnel"].get("pinggy_token", "")
    build_packs(); build_models()
    cfg_view.value = json.dumps(cfg, indent=2)
cfg_reset.on_click(_reset)
sec_cfg = widgets.VBox([
    widgets.HTML(f"<b>Auto-saved to</b> <code>{CONFIG_PATH}</code>"),
    widgets.HBox([saved_tag, cfg_reset]), cfg_view,
    widgets.HTML("<small>⚠ The Pinggy token is stored in this file on your Drive.</small>")])

# ---------- assemble ----------
# Custom collapsible card. The header is an HTML widget with an inline onclick
# that toggles a CSS class on the parent card — so collapse/expand happens
# entirely in the browser (NO Python round-trip → instant, no lag). The body
# is a normal widget container hidden/shown purely by CSS.
def card(title, body, open=True):
    hd = widgets.HTML(
        "<div class='cc-hd' onclick=\"this.closest('.cc-card').classList.toggle('collapsed')\">"
        f"<span class='cc-chev'>&#9656;</span>{title}</div>")
    body_box = widgets.VBox([body], layout=widgets.Layout(padding="6px 16px 16px"))
    body_box.add_class("cc-body")
    wrap = widgets.VBox([hd, body_box])
    wrap.add_class("cc-card")
    if not open:
        wrap.add_class("collapsed")
    return wrap

# tag buttons so the CSS can theme them
for _b in (env_btn, packs_btn, pip_btn, models_btn, launch_btn): _b.add_class("cc-btn")
for _b in (packs_add, model_add, log_refresh, restart_btn, reqs_btn): _b.add_class("cc-ghost")
for _b in (stop_btn, cfg_reset):                                 _b.add_class("cc-danger")

build_packs()
build_models()

CSS = """
<style>
.cc-panel { max-width: 920px; font-family: ui-monospace, Menlo, Consolas, monospace; }

/* cards */
.cc-panel .cc-card { border: 1px solid #28303b; border-radius: 10px;
  background: #151a21; margin-bottom: 12px; overflow: hidden; }
.cc-panel .cc-hd { display: flex; align-items: center; width: 100%;
  padding: 12px 16px; background: #171b22; color: #e7ecf3;
  font-weight: 600; font-size: 14px; cursor: pointer; user-select: none; }
.cc-panel .cc-hd:hover { background: #1b212a; }
.cc-panel .cc-chev { color: #2dd4bf; margin-right: 10px; display: inline-block;
  transition: transform .15s; transform: rotate(90deg); }   /* open → points down */
.cc-panel .cc-card.collapsed .cc-chev { transform: rotate(0deg); }  /* collapsed → points right */
.cc-panel .cc-card.collapsed .cc-body { display: none; }

/* list rows */
.cc-panel .cc-row { padding: 1px 0; }
.cc-panel .cc-row .widget-checkbox { margin: 0 !important; }
.cc-panel .cc-row label { overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.cc-panel input[type=checkbox], .cc-panel input[type=radio] { accent-color: #2dd4bf; }

/* ⓘ click-to-open hint, so rows stay one line tall */
.cc-panel .cc-help { position: relative; color: #2dd4bf; cursor: pointer;
  font-size: 15px; margin: 0 8px 0 -6px; user-select: none; }
.cc-panel .cc-help:hover { color: #34e5d2; }
.cc-panel .cc-help .cc-pop { display: none; }
.cc-panel .cc-help.open .cc-pop { display: block; position: absolute; z-index: 50;
  top: 22px; left: -8px; width: 470px; padding: 10px 12px;
  background: #0a0d12; border: 1px solid #2dd4bf; border-radius: 8px;
  color: #cbd5e1; font-size: 12px; line-height: 1.5; font-weight: 400;
  cursor: auto; box-shadow: 0 8px 24px rgba(0,0,0,.55); }
.cc-panel .cc-help .cc-pop code { color: #2dd4bf; font-size: 11.5px; }

/* primary buttons */
.cc-panel .cc-btn { background: #2dd4bf !important; color: #062420 !important;
  border: none !important; font-weight: 700 !important; border-radius: 8px !important; box-shadow: none !important; }
.cc-panel .cc-btn:hover { background: #34e5d2 !important; }
/* ghost buttons */
.cc-panel .cc-ghost { background: transparent !important; color: #e7ecf3 !important;
  border: 1px solid #28303b !important; border-radius: 8px !important; box-shadow: none !important; }
.cc-panel .cc-ghost:hover { border-color: #2dd4bf !important; color: #2dd4bf !important; }
/* danger buttons */
.cc-panel .cc-danger { background: transparent !important; color: #f87171 !important;
  border: 1px solid rgba(248,113,113,.4) !important; border-radius: 8px !important; box-shadow: none !important; }
.cc-panel .cc-danger:hover { background: rgba(248,113,113,.14) !important; }
/* remove buttons */
.cc-panel .cc-rm { background: transparent !important; border: none !important; box-shadow: none !important;
  color: #f87171 !important; font-weight: 700 !important; min-width: 0 !important; padding: 0 !important; }
.cc-panel .cc-rm:hover { background: rgba(248,113,113,.15) !important; border-radius: 6px; }

/* text inputs / textareas */
.cc-panel .widget-text input, .cc-panel .widget-password input, .cc-panel textarea {
  background: #0a0d12 !important; color: #e7ecf3 !important;
  border: 1px solid #28303b !important; border-radius: 8px !important;
  font-family: ui-monospace, Menlo, Consolas, monospace !important; }

/* log console */
.cc-panel .cc-log { display: flex; flex-direction: column-reverse;
  max-height: 260px; overflow-y: auto; background: #090c11; border: 1px solid #28303b;
  border-radius: 8px; padding: 8px 10px; margin-top: 8px;
  font-family: ui-monospace, Menlo, Consolas, monospace; font-size: 12px; line-height: 1.55;
  color: #93a0b1; white-space: pre-wrap; word-break: break-word; }
.cc-panel .cc-log .ok   { color: #4ade80; }
.cc-panel .cc-log .bad  { color: #f87171; }
.cc-panel .cc-log .warn { color: #fbbf24; }
.cc-panel .cc-log .head { color: #e7ecf3; font-weight: 600; }
.cc-panel .cc-log .dim  { color: #5f6c7d; }
</style>
"""

panel = widgets.VBox([
    card("01 · Environment",       sec_env,    open=True),
    card("02 · Node Packs",        sec_packs,  open=True),
    card("03 · Extra pip",         sec_pip,    open=False),
    card("04 · Models",            sec_models, open=False),
    card("05 · Launch & Tunnel",   sec_launch, open=True),
    card("06 · Server log",        sec_logs,   open=False),
    card("07 · Config",            sec_cfg,    open=False),
])
panel.add_class("cc-panel")
display(widgets.HTML(CSS),
        widgets.HTML("<h2 style='margin:6px 0;font-family:ui-monospace,Menlo,monospace;"
                     "font-weight:650;color:#e7ecf3'>🎛️ ComfyUI · Colab Control</h2>"),
        status_html, panel)
```
