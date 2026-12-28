"""Tests for colab/colab_launcher_cells.py, run against the real cell source.

    python tests/test_colab_launcher.py

The three cells are executed in one namespace, as Colab does, with Drive/ComfyUI
paths in a temp dir and google.colab, ipywidgets, pinggy and subprocess stubbed.
No network (one check talks to a throwaway server on 127.0.0.1). One test builds
a temp venv and runs a real `pip install --target` on locally made wheels.

LAUNCHER_SRC=<path> runs the same tests against another copy of the cells, e.g.
`git show <rev>:colab/colab_launcher_cells.py` to see which ones it fails.
"""

from __future__ import annotations

import atexit
import contextlib
import io
import json
import os
import shutil
import site
import subprocess
import sys
import sysconfig
import tempfile
import threading
import traceback
import types
import zipfile
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "colab"))
import build_colab_md  # noqa: E402

SRC = Path(os.environ.get("LAUNCHER_SRC") or REPO / "colab" / "colab_launcher_cells.py")
NEW_SIAX = "https://huggingface.co/uwg/upscaler/resolve/main/ESRGAN/4x_NMKD-Siax_200k.pth"
OLD_SIAX = "https://icedrive.net/1/43GNBihZyi"
HTML_PAGE = b"<!DOCTYPE html>\n<html><head><title>Icedrive</title></head></html>"


# ---- stubs ------------------------------------------------------------------
class Layout:
    def __init__(self, **kw):
        self.display = None
        self.__dict__.update(kw)


class Widget:
    """Enough of ipywidgets: `.value` fires observers only when it CHANGES, and
    `click()` does nothing on a disabled button, like a browser."""

    def __init__(self, *args, **kw):
        self._observers, self._clicks, self.classes = [], [], []
        self._value = kw.pop("value", "")
        layout = kw.pop("layout", None)
        self.layout = layout if isinstance(layout, Layout) else Layout(**(layout or {}))
        self.disabled = False
        self.description = ""
        self.children = tuple(args[0]) if args and isinstance(args[0], (list, tuple)) else ()
        if args and isinstance(args[0], str):
            self._value = args[0]
        self.__dict__.update(kw)

    @property
    def value(self):
        return self._value

    @value.setter
    def value(self, new):
        old, self._value = self._value, new
        if old != new:
            for fn in list(self._observers):
                fn({"new": new, "old": old})

    def observe(self, fn, names=None):
        self._observers.append(fn)

    def on_click(self, fn):
        self._clicks.append(fn)

    def click(self):
        if not self.disabled:
            for fn in self._clicks:
                fn(self)

    def add_class(self, name):
        self.classes.append(name)


def fake_widgets():
    mod = types.ModuleType("ipywidgets")
    for name in ("HTML", "VBox", "HBox", "GridBox", "Button", "Checkbox", "Text", "Password",
                 "Textarea", "RadioButtons", "Combobox", "BoundedIntText"):
        setattr(mod, name, type(name, (Widget,), {}))
    mod.Layout = Layout
    return mod


class SecretNotFoundError(Exception):
    pass


class NotebookAccessError(Exception):
    pass


class Secrets:
    """google.colab.userdata: name -> str, or an exception instance to raise."""

    def __init__(self, values):
        self.values, self.calls = dict(values), []

    @property
    def value(self):
        return self.values.get("COMFY_PASSWORD")

    @value.setter
    def value(self, new):              # the tunnel password
        self.values["COMFY_PASSWORD"] = new

    def get(self, name):
        assert name in ("COMFY_PASSWORD", "PINGGY_TOKEN", "OPENROUTER_API_KEY"), name
        assert threading.current_thread() is threading.main_thread()
        self.calls.append(name)
        value = self.values.get(name)
        if isinstance(value, BaseException):
            raise value
        if value is None:
            raise SecretNotFoundError(name)
        return value


class Tunnel:
    def __init__(self):
        self.urls = ["http://x.example.pinggy.link", "https://x.example.pinggy.link"]
        self.active, self.stopped = True, False

    def is_active(self):
        return self.active

    def stop(self):
        self.stopped, self.active = True, False


class Pinggy(types.ModuleType):
    def __init__(self):
        super().__init__("pinggy")
        self.calls, self.tunnels, self.errors = [], [], []

    def start_tunnel(self, **kw):
        self.calls.append(kw)
        if self.errors:
            error = self.errors.pop(0)
            if error:
                raise error
        self.tunnels.append(Tunnel())
        return self.tunnels[-1]


class FakeProc:
    pid = 999999

    def __init__(self, code=None):
        self.code = code

    def poll(self):
        return self.code

    def wait(self, timeout=None):
        self.code = 0 if self.code is None else self.code
        return self.code

    def terminate(self):
        self.code = -15

    kill = terminate


class Log(list):
    def __call__(self, msg=""):
        self.append(str(msg))

    def clear(self):
        del self[:]

    @property
    def text(self):
        return "\n".join(self)


# ---- loading ----------------------------------------------------------------
def cell_sources():
    _, cells = build_colab_md.split_cells(SRC.read_text(encoding="utf-8").splitlines(True))
    return ["\n".join(c["body"]).strip("\n") + "\n" for c in cells]


class Env:
    """The launcher, loaded into a fresh temp tree. `cells=3` builds the panel."""

    def __init__(self, cells=2, config=None, raw_config=None, secrets=None, colab_secrets=True,
                 bak=None):
        self.root = Path(tempfile.mkdtemp(prefix="launcher_test_"))
        atexit.register(shutil.rmtree, self.root, ignore_errors=True)
        self.drive_dir, self.comfy = self.root / "drive", self.root / "ComfyUI"
        self.drive_dir.mkdir()
        self.config_path = self.drive_dir / "launcher_config.json"
        if config is not None:
            raw_config = json.dumps(config)
        if raw_config is not None:
            self.config_path.write_text(raw_config, encoding="utf-8")
        if bak is not None:
            (self.drive_dir / "launcher_config.json.bak").write_text(json.dumps(bak))

        self.secrets, self.pinggy = Secrets(secrets or {}), Pinggy()
        google, colab = types.ModuleType("google"), types.ModuleType("google.colab")
        colab.drive = types.SimpleNamespace(mount=lambda *a, **k: None)
        google.colab = colab
        if colab_secrets:                   # without it, importing userdata fails
            colab.userdata = self.secrets
        ipython, display = types.ModuleType("IPython"), types.ModuleType("IPython.display")
        display.display, ipython.display = (lambda *a: None), display
        sys.modules.update({"google": google, "google.colab": colab, "pinggy": self.pinggy,
                            "IPython": ipython, "IPython.display": display,
                            "ipywidgets": fake_widgets()})

        cell1, cell2, cell3 = cell_sources()[:3]
        cell1 = cell1.replace("'/content/drive/MyDrive/ComfyUI'", repr(str(self.drive_dir)))
        cell1 = cell1.replace("'/content/ComfyUI'", repr(str(self.comfy)))
        self.ns = ns = {"__name__": "launcher_cells"}
        saved = sysconfig.get_path, site.getsitepackages, list(sys.path)
        sandbox = str(self.root / "site")
        os.mkdir(sandbox)
        sysconfig.get_path, site.getsitepackages = (lambda *a, **k: sandbox), (lambda: [sandbox])
        try:
            with contextlib.redirect_stdout(io.StringIO()):
                exec(compile(cell1, "cell1", "exec"), ns)
                exec(compile(cell2, "cell2", "exec"), ns)
                ns["LOG_PATH"] = str(self.root / "comfy.log")
                ns["PIP_CACHE"] = str(self.root / "pip_cache")
                ns["TIMINGS_PATH"] = str(self.root / "timings.jsonl")
                # Nothing below may touch the real machine.
                self.port = False
                ns["_port_open"] = lambda *a, **k: self.port
                ns["_orphan_comfy_pids"] = lambda: [4242]
                self.commands, self.run_hook = [], None
                ns["_run"] = self._run
                ns["_git_head"] = lambda path: "abc1234"
                ns["PREWARM_ENABLED"] = False
                ns["TEMPLATE_MEDIA_AT_LAUNCH"] = False
                ns["TUNNEL_CHECK_WAIT_S"] = 0
                ns["STALE_CLICK_S"] = 0
                self.statuses = []
                if cells == 3:
                    exec(compile(cell3, "cell3", "exec"), ns)
                    ns["STALE_CLICK_S"] = 0
        finally:
            sysconfig.get_path, site.getsitepackages = saved[0], saved[1]
            sys.path[:] = saved[2]
        self.deps = Path(ns["PY_DEPS"])
        self.log = Log()
        self.status = 401
        ns["_http_status"] = lambda url, timeout: self._http(url)

    def _http(self, url):
        assert url.startswith("https://") and "@" not in url
        if isinstance(self.status, BaseException):
            raise self.status
        return self.status

    def _run(self, cmd, log, cwd=None, extra_env=None):
        self.commands.append([str(c) for c in cmd])
        return (self.run_hook(self.commands[-1], log) if self.run_hook else 0) or 0

    def __getitem__(self, name):
        return self.ns[name]

    def __setitem__(self, name, value):
        self.ns[name] = value

    def pip_calls(self):
        return [c for c in self.commands if "install" in c and "pip" in c]

    def set_status(self, state):
        self.statuses.append(state)

    def install_comfy(self):
        self.comfy.mkdir(exist_ok=True)
        (self.comfy / "main.py").write_text("")

    def make_dist(self, name, version, requires=()):
        info = self.deps / f"{name}-{version}.dist-info"
        info.mkdir()
        lines = ["Metadata-Version: 2.1", f"Name: {name}", f"Version: {version}"]
        lines += [f"Requires-Dist: {r}" for r in requires]
        (info / "METADATA").write_text("\n".join(lines) + "\n")
        return info

    def model(self, name="m.pth", url="https://example/m.pth"):
        m = {"folder": "models/upscale_models", "file": name, "url": url, "enabled": True}
        path = self.drive_dir / m["folder"] / name
        path.parent.mkdir(parents=True, exist_ok=True)
        return m, path

    def fake_wget(self, body, rc=0, interrupt=False):
        def hook(cmd, log):
            if cmd[0] == "wget":
                Path(cmd[cmd.index("-O") + 1]).write_bytes(body)
                if interrupt:
                    raise KeyboardInterrupt
                return rc
        self.run_hook = hook

    def launch(self, **kw):
        urls = []
        self["launch_comfy"]("", self.log, self.set_status, urls.append, **kw)
        return urls

    def fake_boot(self, lines="booting\n", interrupt=False, exit_code=None):
        """Popen for ComfyUI: writes a log; the port answers unless told not to."""
        def popen(argv, stdout=None, **kw):
            stdout.write(lines)
            stdout.flush()
            self.parent_log_handle = stdout
            self.proc = FakeProc(exit_code)
            self.port = exit_code is None and not interrupt
            return self.proc

        fake = types.SimpleNamespace(Popen=popen, PIPE=-1, STDOUT=-2, run=subprocess.run)
        self["subprocess"] = fake
        self["os"] = _OsProxy()
        if interrupt:
            def boom(*a, **k):
                raise KeyboardInterrupt
            self["_port_open"] = lambda *a, **k: boom() if hasattr(self, "proc") else False


class _OsProxy:
    """`os`, minus the ability to signal a process group."""

    def __getattr__(self, name):
        if name in ("killpg", "getpgid", "kill"):
            def refuse(*a):
                raise OSError("no signals in tests")
            return refuse
        return getattr(os, name)


TESTS = []


def test(fn):
    TESTS.append(fn)
    return fn


# ---- static checks ----------------------------------------------------------
@test
def cells_compile_and_outputs_are_in_sync():
    if os.environ.get("LAUNCHER_SRC"):
        return
    sources = cell_sources()
    assert len(sources) == 4
    for i, src in enumerate(sources):
        compile(src, f"cell{i + 1}", "exec")
        assert src.startswith("#@title"), i
    preamble, cells = build_colab_md.split_cells(
        (REPO / "colab" / "colab_recovery_cells.py").read_text(encoding="utf-8").splitlines(True))
    assert (REPO / "colab" / "colab-recovery.md").read_text(encoding="utf-8") == \
        build_colab_md.render("ComfyUI · Colab recovery", "colab_recovery_cells.py", preamble, cells)
    nb = json.loads((REPO / "colab" / "ComfyUI Launcher.ipynb").read_text(encoding="utf-8"))
    code = nb["cells"]
    assert ["".join(c["source"]) for c in code] == sources, "notebook out of date: re-run the builder"
    assert all(c["outputs"] == [] and c["execution_count"] is None for c in code)
    ids = [c["metadata"]["id"] for c in code]
    assert ids[:3] == ["iCDA8yyYzS2P", "ZEMHeShR1qFz", "KLiH7DgV1qif"] and len(set(ids)) == 4, ids
    assert "widgets" not in nb["metadata"]
    md = (REPO / "colab" / "colab-launcher.md").read_text(encoding="utf-8")
    preamble, cells = build_colab_md.split_cells(SRC.read_text(encoding="utf-8").splitlines(True))
    assert md == build_colab_md.render("ComfyUI · Colab launcher", SRC.name, preamble, cells,
                                       "ComfyUI Launcher.ipynb"), "markdown out of date"


# ---- 1 & 10: pip ------------------------------------------------------------
@test
def pip_never_writes_straight_into_drive_deps():
    e = Env()
    pack = e.drive_dir / "custom_nodes" / "p"
    pack.mkdir()
    (pack / "requirements.txt").write_text("nothing-like-this\n")
    e["_install_reqs"](str(pack), e.log)
    e["install_all_reqs"]({"node_packs": [{"name": "p"}]}, e.log)
    calls = e.pip_calls()
    assert len(calls) == 2
    for c in calls:
        target = c[c.index("--target") + 1]
        assert not target.startswith(str(e.drive_dir)), c
        assert not Path(target).exists(), "the staging folder must be removed"


@test
def requirement_check_reads_versions_markers_extras_and_deps():
    e = Env()
    e.make_dist("zz_alpha", "1.2.0", ["zz-beta>=2", 'zz-gamma; extra == "fancy"',
                                      'zz-never; python_version < "3"'])
    e.make_dist("zz_beta", "2.0")
    ok = lambda spec: e["_unsatisfied"]([spec]) is None
    assert ok("zz-alpha") and ok("ZZ_Alpha>=1.2,<2") and ok("zz-alpha==1.2.0")
    assert not ok("zz-alpha==1.3") and not ok("zz-alpha[fancy]") and not ok("zz-missing")
    assert ok('zz-missing; python_version < "3"')
    assert not ok("git+https://example/x.git") and not ok("zz-alpha @ https://example/a.whl")
    e.make_dist("zz_gamma", "1")
    assert ok("zz-alpha[fancy]")
    shutil.rmtree(e.deps / "zz_beta-2.0.dist-info")
    assert not ok("zz-alpha"), "a missing dependency must count"
    for bad in ("-r other.txt", "-e .", "--index-url https://x", "zz-beta \\"):
        req = e.root / "r.txt"
        req.write_text(bad + "\n")
        assert not e["requirements_satisfied"](str(req)), bad
    e.make_dist("zz_beta", "2.0")
    req.write_text("# comment\nzz-alpha>=1  # trailing\n\n")
    assert e["requirements_satisfied"](str(req))
    e.make_dist("zz_alpha", "1.1.0")
    assert not e["requirements_satisfied"](str(req)), "two dist-infos can't be trusted"


@test
def manager_requirements_skip_pip_only_when_truly_satisfied():
    e = Env()
    mgr = e.drive_dir / "custom_nodes" / "ComfyUI-Manager"
    mgr.mkdir()
    (mgr / "requirements.txt").write_text("zz-alpha>=1\n")
    e.install_comfy()
    e["install_comfy_requirements"] = lambda force, log: True
    e["checkout_comfy"] = lambda ref, log: True
    e.make_dist("zz_alpha", "1.0")
    assert e["bootstrap_env"](False, e.log) is not False
    assert not e.pip_calls(), e.commands
    assert e["bootstrap_env"](True, e.log) is not False     # Force overrides the check
    assert len(e.pip_calls()) == 1


@test
def extra_pip_respects_version_specifiers():
    e = Env()
    e.make_dist("kornia_zz", "0.8.0")
    e["install_extra_pip"]('"kornia_zz==0.7.3"', e.log)
    assert e.pip_calls() and e.pip_calls()[0][-1] == "kornia_zz==0.7.3", e.commands
    e.commands.clear()
    e["install_extra_pip"]('"kornia_zz>=0.8"', e.log)
    assert not e.commands


def make_wheel(folder, name, version, files, scripts=None, extra_record=()):
    info = f"{name}-{version}.dist-info"
    entries = dict(files)
    entries[f"{info}/METADATA"] = f"Metadata-Version: 2.1\nName: {name}\nVersion: {version}\n"
    entries[f"{info}/WHEEL"] = "Wheel-Version: 1.0\nRoot-Is-Purelib: true\nTag: py3-none-any\n"
    if scripts:
        entries[f"{info}/entry_points.txt"] = "[console_scripts]\n" + "".join(
            f"{k} = {v}\n" for k, v in scripts.items())
    record = "".join(f"{p},,\n" for p in entries) + f"{info}/RECORD,,\n"
    with zipfile.ZipFile(folder / f"{name}-{version}-py3-none-any.whl", "w") as z:
        for path, data in entries.items():
            z.writestr(path, data)
        z.writestr(f"{info}/RECORD", record)


class Pip:
    """A real, offline pip from a temp venv, wired into the launcher."""

    def __init__(self, e):
        self.e = e
        venv = e.root / "venv"
        subprocess.run([sys.executable, "-m", "venv", str(venv)], check=True)
        self.py = str(venv / "bin" / "python")
        self.wheels = e.root / "wheels"
        self.wheels.mkdir()
        self.offline = ["--no-index", "--find-links", str(self.wheels), "--disable-pip-version-check"]

        def run(cmd, log, cwd=None, extra_env=None):
            r = subprocess.run(cmd, capture_output=True, text=True,
                               env=dict(os.environ, **(extra_env or {})))
            if r.returncode:
                log(r.stdout + r.stderr)
            return r.returncode

        e["_run"], e["PIP"] = run, [self.py, "-m", "pip"]

    def wheel(self, name, version, files, **kw):
        make_wheel(self.wheels, name, version, files, **kw)

    def ns(self, name, version, *mods):
        """A package in the shared namespace folder `zz_shared/`."""
        self.wheel(name, version, {f"zz_shared/{m}.py": f"V = '{version}'\n" for m in mods})

    def install(self, *specs, force=False):
        extra = (True,) if force else ()
        return self.e["_pip_target"](self.offline + list(specs), self.e.log, *extra)


def snapshot(folder):
    return {str(p.relative_to(folder)): (p.read_bytes() if p.is_file() else None)
            for p in sorted(folder.rglob("*"))}


@test
def namespace_packages_survive_each_other():
    for order in (("zz_nsa", "zz_nsb"), ("zz_nsb", "zz_nsa")):
        e = Env()
        pip = Pip(e)
        for v in ("1", "2"):
            pip.ns("zz_nsa", v, "a")
        pip.ns("zz_nsb", "1", "b")
        for name in order:
            assert pip.install(f"{name}==1") == 0, e.log.text
        shared = e.deps / "zz_shared"
        assert (shared / "a.py").exists() and (shared / "b.py").exists(), (order, list(shared.iterdir()))
        assert pip.install("zz_nsa==2") == 0
        assert "'2'" in (shared / "a.py").read_text() and "'1'" in (shared / "b.py").read_text()


@test
def a_file_two_packages_list_is_not_deleted_with_one():
    e = Env()
    pip = Pip(e)
    pip.wheel("zz_nsa", "1", {"zz_shared/__init__.py": "", "zz_shared/a.py": ""})
    pip.wheel("zz_nsa", "2", {"zz_other/a.py": ""})
    pip.wheel("zz_nsb", "1", {"zz_shared/__init__.py": "", "zz_shared/b.py": ""})
    assert pip.install("zz_nsa==1") == 0 and pip.install("zz_nsb") == 0
    assert pip.install("zz_nsa==2") == 0
    assert (e.deps / "zz_shared" / "__init__.py").exists()
    assert not (e.deps / "zz_shared" / "a.py").exists()


@test
def upgrade_replaces_code_and_drops_removed_files():
    e = Env()
    pip = Pip(e)
    pip.wheel("zz_toy", "1", {"zz_toy/__init__.py": "V = 1\n", "zz_toy/old/gone.py": "x = 1\n"})
    pip.wheel("zz_toy", "2", {"zz_toy/__init__.py": "V = 2\n"})
    assert pip.install("zz_toy==1") == 0
    cache = e.deps / "zz_toy" / "old" / "__pycache__"
    cache.mkdir(exist_ok=True)
    (cache / "gone.cpython-999.pyc").write_bytes(b"x")      # written by a later import
    assert pip.install("zz_toy==2") == 0
    assert (e.deps / "zz_toy" / "__init__.py").read_text() == "V = 2\n"
    assert not (e.deps / "zz_toy" / "old").exists()
    assert sorted(p.name for p in e.deps.glob("zz_toy-*")) == ["zz_toy-2.dist-info"]


@test
def old_code_under_new_metadata_is_repaired():
    e = Env()
    pip = Pip(e)
    for v in ("1", "2"):
        pip.wheel("zz_toy", v, {"zz_toy/__init__.py": f"V = {v}\n"})
    direct = [pip.py, "-m", "pip", "install", "--target", str(e.deps)] + pip.offline
    for v in ("1", "2"):
        subprocess.run(direct + [f"zz_toy=={v}"], check=True, capture_output=True)
    code = e.deps / "zz_toy" / "__init__.py"
    assert code.read_text() == "V = 1\n" and len(list(e.deps.glob("zz_toy-*"))) == 2
    assert e["_unsatisfied"](["zz_toy==2"]) is not None
    assert pip.install("zz_toy==2") == 0
    assert code.read_text() == "V = 2\n"
    assert sorted(p.name for p in e.deps.glob("zz_toy-*")) == ["zz_toy-2.dist-info"]
    assert e["_unsatisfied"](["zz_toy==2"]) is None


@test
def a_same_version_package_is_not_rewritten_unless_forced():
    e = Env()
    pip = Pip(e)
    pip.wheel("zz_toy", "1", {"zz_toy/__init__.py": "V = 1\n"})
    assert pip.install("zz_toy") == 0
    code = e.deps / "zz_toy" / "__init__.py"
    code.write_text("marker\n")
    assert pip.install("zz_toy") == 0 and code.read_text() == "marker\n"
    assert pip.install("zz_toy", force=True) == 0 and code.read_text() == "V = 1\n"
    code.write_text("marker\n")
    e["install_extra_pip"](" ".join(["zz_toy"] + pip.offline), e.log, force=True)
    assert code.read_text() == "V = 1\n", e.log.text


@test
def a_failed_pip_leaves_drive_deps_byte_identical():
    e = Env()
    pip = Pip(e)
    pip.wheel("zz_toy", "1", {"zz_toy/__init__.py": ""})
    assert pip.install("zz_toy") == 0
    before = snapshot(e.deps)
    assert pip.install("zz_toy", "zz_does_not_exist", force=True) != 0
    assert snapshot(e.deps) == before


@test
def an_interrupted_or_failed_merge_reads_as_not_installed():
    for error in (OSError("no space left on device"), KeyboardInterrupt()):
        e = Env()
        pip = Pip(e)
        pip.wheel("zz_toy", "1", {"zz_toy/__init__.py": "V = 1\n", "zz_toy/gone.py": ""})
        pip.wheel("zz_toy", "2", {"zz_toy/__init__.py": "V = 2\n", "zz_toy/new.py": ""})
        assert pip.install("zz_toy==1") == 0

        def copyfile(src, dst, **kw):
            if str(dst).endswith("new.py"):
                raise error
            return shutil.copyfile(src, dst)

        e["shutil"] = types.SimpleNamespace(copyfile=copyfile, rmtree=shutil.rmtree,
                                            copytree=shutil.copytree, which=shutil.which)
        try:
            assert pip.install("zz_toy==2") != 0
            assert "zz-toy was not installed" in e.log.text, e.log.text
        except KeyboardInterrupt:
            assert isinstance(error, KeyboardInterrupt)
        assert not list(e.deps.glob("zz_toy-*.dist-info"))
        assert e["_unsatisfied"](["zz_toy"]) is not None
        e["shutil"] = shutil
        assert pip.install("zz_toy==2") == 0, e.log.text      # and a retry is clean
        assert not (e.deps / "zz_toy" / "gone.py").exists()
        assert sorted(p.name for p in e.deps.glob("zz_toy*")) == ["zz_toy", "zz_toy-2.dist-info"]


@test
def hostile_record_paths_cannot_leave_drive_deps():
    e = Env()
    pip = Pip(e)
    for v in ("1", "2"):
        pip.wheel("zz_toy", v, {"zz_toy/__init__.py": f"V = {v}\n"})
    assert pip.install("zz_toy==1") == 0
    outside = e.root / "outside"
    outside.mkdir()
    victims = [outside / "a", e.deps.parent / "b", e.deps.parent.parent / "c"]
    for v in victims:
        v.write_text("keep")
    os.symlink(outside, e.deps / "link")
    with open(e.deps / "zz_toy-1.dist-info" / "RECORD", "a") as f:
        for entry in (str(victims[0]), "../b", "../../../c", "zz_toy/../../b", "link/a",
                      "../../link/a", ".", "../..", ""):
            f.write(f"{entry},,\n")
    assert pip.install("zz_toy==2") == 0, e.log.text
    assert all(v.read_text() == "keep" for v in victims)
    # Writing through the symlinked folder is refused too.
    pip.wheel("zz_evil", "1", {"link/written.py": ""})
    assert pip.install("zz_evil") != 0 and not (outside / "written.py").exists()
    assert e["_unsatisfied"](["zz_evil"]) is not None
    for entry, safe in (("../../bin/x", "bin/x"), ("a/b", "a/b"), ("/etc/x", None),
                        ("../x", None), ("../../../x", None), ("../..", None)):
        assert e["_record_path"](entry) == safe, entry


@test
def console_scripts_land_in_bin_and_are_removed_on_upgrade():
    e = Env()
    pip = Pip(e)
    pip.wheel("zz_cli", "1", {"zz_cli.py": "def main(): pass\n"}, scripts={"zz-old": "zz_cli:main"})
    pip.wheel("zz_cli", "2", {"zz_cli.py": "def main(): pass\n"}, scripts={"zz-new": "zz_cli:main"})
    assert pip.install("zz_cli==1") == 0
    script = e.deps / "bin" / "zz-old"
    assert script.is_file() and os.access(script, os.X_OK), list(e.deps.rglob("*"))
    assert pip.install("zz_cli==2") == 0
    assert (e.deps / "bin" / "zz-new").is_file() and not script.exists()


@test
def a_staged_package_without_record_is_copied_without_deleting():
    e = Env()
    e.make_dist("zz_toy", "1")
    (e.deps / "zz_toy-1.dist-info" / "RECORD").write_text("zz_toy/old.py,,\n")
    (e.deps / "zz_toy").mkdir()
    (e.deps / "zz_toy" / "old.py").write_text("")

    def run(cmd, log, cwd=None, extra_env=None):
        stage = Path(cmd[cmd.index("--target") + 1])
        (stage / "zz_toy").mkdir()
        (stage / "zz_toy" / "new.py").write_text("")
        (stage / "zz_toy-2.dist-info").mkdir()
        (stage / "zz_toy-2.dist-info" / "METADATA").write_text("Name: zz_toy\nVersion: 2\n")
        return 0

    e["_run"] = run
    assert e["_pip_target"](["zz_toy"], e.log) == 0
    assert (e.deps / "zz_toy" / "old.py").exists() and (e.deps / "zz_toy" / "new.py").exists()
    assert "no RECORD" in e.log.text
    assert sorted(p.name for p in e.deps.glob("*.dist-info")) == ["zz_toy-2.dist-info"]


# ---- 2: models --------------------------------------------------------------
def safetensors(data_len=16, claimed=16):
    header = json.dumps({"t": {"dtype": "U8", "shape": [claimed], "data_offsets": [0, claimed]}})
    return len(header).to_bytes(8, "little") + header.encode() + b"\0" * data_len


@test
def a_bad_download_never_gets_the_final_name():
    for name, body, rc, why in [
        ("m.pth", HTML_PAGE, 0, "web page"), ("m.pth", b"", 0, "empty"),
        ("m.pth", b"half", 4, "exit code 4"),
        ("m.safetensors", b"garbage bytes here", 0, "safetensors"),
        ("m.safetensors", safetensors(data_len=4), 0, "truncated"),
    ]:
        e = Env()
        m, path = e.model(name)
        e.fake_wget(body, rc)
        e["download_models"]({"models": [m]}, e.log)
        assert not path.exists() and not Path(f"{path}.part").exists(), (name, why)
        assert why in e.log.text and "Models ready" not in e.log.text, e.log.text


@test
def an_interrupted_download_leaves_nothing():
    e = Env()
    m, path = e.model()
    e.fake_wget(b"half a model", interrupt=True)
    try:
        e["download_models"]({"models": [m]}, e.log)
    except KeyboardInterrupt:
        pass
    assert not path.exists() and not Path(f"{path}.part").exists()


@test
def a_good_download_is_saved_and_a_leftover_part_is_not_resumed():
    e = Env()
    m, path = e.model("m.safetensors")
    Path(f"{path}.part").write_bytes(b"another url's bytes")
    e.fake_wget(safetensors())
    e["download_models"]({"models": [m]}, e.log)
    assert path.read_bytes() == safetensors() and "Models ready" in e.log.text
    wget = [c for c in e.commands if c[0] == "wget"][0]
    assert "-c" not in wget and wget[wget.index("-O") + 1].endswith(".part")


@test
def broken_files_show_as_broken_and_are_refetched_without_deleting():
    e = Env()
    m, path = e.model()
    for body in (b"", HTML_PAGE):
        path.write_bytes(body)
        assert not e["model_present"](m), body
    e.fake_wget(b"x", rc=1)
    e["download_models"]({"models": [m]}, e.log)
    assert path.read_bytes() == HTML_PAGE, "a failed retry must not delete what was there"
    e.fake_wget(b"real weights")
    e["download_models"]({"models": [m]}, e.log)
    assert path.read_bytes() == b"real weights" and e["model_present"](m)
    with open(path, "wb") as f:           # big files are not opened or judged
        f.write(b"<html>")
        f.truncate(e["MODEL_SNIFF_MAX_BYTES"] + 1)
    assert e["model_present"](m)


@test
def only_the_dead_siax_url_is_migrated():
    mine = {"folder": "models/upscale_models", "file": "other.pth", "url": "https://mine/x", "enabled": True}
    old = {"folder": "models/upscale_models", "file": "4x_NMKD-Siax_200k.pth", "url": OLD_SIAX, "enabled": True}
    e = Env(config={"models": [old, mine]})
    urls = {m["file"]: m["url"] for m in e["load_config"]()["models"]}
    assert urls["4x_NMKD-Siax_200k.pth"] == NEW_SIAX and urls["other.pth"] == "https://mine/x"
    fresh = Env()["load_config"]()["models"]
    assert NEW_SIAX in [m["url"] for m in fresh] and OLD_SIAX not in [m["url"] for m in fresh]


# ---- 3: config --------------------------------------------------------------
@test
def a_damaged_config_is_backed_up_and_announced():
    for raw in ("{ not json", "[1, 2]", "", '{"models": [{"file": "x"}]}'):
        e = Env(cells=3, raw_config=raw)
        backups = list(e.drive_dir.glob("launcher_config.json.damaged-*"))
        assert backups and backups[0].read_text() == raw, raw
        assert "damaged" in e["notice_html"].value, raw
        e["pip_text"].value = "changed"                 # first save overwrites the damage
        assert backups[0].read_text() == raw


@test
def the_last_good_copy_is_recovered():
    e = Env(cells=3)
    e["pip_text"].value = "mine"
    e.config_path.write_text("{ truncated")
    with contextlib.redirect_stdout(io.StringIO()):
        assert e["load_config"]()["extra_pip"] == "mine"
    assert any(".bak" in n for n in e["CONFIG_NOTICES"])


@test
def nothing_is_overwritten_when_the_backup_fails():
    e = Env(raw_config="{ broken")
    real = shutil.copyfile

    def fail(*a, **k):
        raise OSError("drive full")

    e["shutil"] = types.SimpleNamespace(copyfile=fail, which=shutil.which, rmtree=shutil.rmtree)
    try:
        with contextlib.redirect_stdout(io.StringIO()):
            cfg = e["load_config"]()
        assert e["save_config"](cfg) is False
        assert e.config_path.read_text() == "{ broken"
    finally:
        e["shutil"] = shutil
        assert shutil.copyfile is real


# ---- 4: packs ---------------------------------------------------------------
@test
def a_failed_pull_is_reported_and_never_called_up_to_date():
    e = Env()
    (e.drive_dir / "custom_nodes" / "stuck").mkdir()
    e.run_hook = lambda cmd, log: 1 if "pull" in cmd else 0
    cfg = {"settings": {"packs_update_mode": "pull"},
           "node_packs": [{"name": "stuck", "url": "u", "enabled": True}]}
    e["sync_packs"](cfg, e.log)
    assert "already up to date" not in e.log.text
    summary = [l for l in e.log if "Finished" in l or "Done" in l]
    assert summary and "✔" not in summary[0] and "stuck" in summary[0], e.log.text
    assert not any(w in c for c in e.commands for w in ("reset", "checkout", "stash", "clean"))


def _git(path, *args):
    subprocess.run(["git", "-C", str(path), "-c", "user.name=t", "-c", "user.email=t@t"] + list(args),
                   check=True, capture_output=True)


def _linking_pack(e):
    """ComfyUI-Easy-Media with one file that hardlinks and many that do not."""
    pack = e.drive_dir / "custom_nodes" / "ComfyUI-Easy-Media"
    (pack / "utils").mkdir(parents=True)
    (pack / "utils" / "h3 save.py").write_text("import os\nos.link(a, b)\n")
    for i in range(20):
        (pack / f"other{i}.py").write_text("x = 1\n")
    _git(pack, "init", "-q")
    _git(pack, "add", "-A")
    _git(pack, "commit", "-qm", "one")
    return pack


@test
def sync_only_opens_the_files_that_need_the_drive_patch_and_says_done_last():
    e = Env()
    pack = _linking_pack(e)
    opened, read = [], e["_read_text"]
    e["_read_text"] = lambda path: (opened.append(os.path.basename(path)), read(path))[1]
    cfg = {"settings": {"packs_update_mode": "pull"},
           "node_packs": [{"name": "ComfyUI-Easy-Media", "url": "u", "enabled": True}]}
    target = pack / "utils" / "h3 save.py"

    e["sync_packs"](cfg, e.log)
    assert "_link_or_copy(a, b)" in target.read_text() and set(opened) == {"h3 save.py"}, opened
    assert e.log[-1].startswith("✔ Done"), e.log.text

    # The next sync restores the file before the pull, so git does not refuse, and patches it again.
    seen = []
    e.run_hook = lambda cmd, log: seen.append(target.read_text()) if "pull" in cmd else 0
    e["sync_packs"](cfg, e.log)
    assert seen == ["import os\nos.link(a, b)\n"]
    assert target.read_text().count("def _link_or_copy") == 1


@test
def the_drive_patch_still_works_without_a_git_checkout():
    e = Env()
    pack = e.drive_dir / "custom_nodes" / "ComfyUI-Easy-Media"
    pack.mkdir()
    (pack / "a.py").write_text("import os\nos.link(a, b)\n")
    e["apply_drive_link_patch"](e.log)
    assert "_link_or_copy(a, b)" in (pack / "a.py").read_text()


@test
def commands_get_no_keyboard_and_git_never_asks_for_a_login():
    log = Log()
    ns = {"__name__": "real_run", "os": os, "shutil": shutil, "subprocess": subprocess}
    source = SRC.read_text(encoding="utf-8")
    start = source.index("def _run(cmd, log, cwd=None, extra_env=None):")
    exec(source[start:source.index("def _git_head(", start)], ns)
    code = "import os, sys; print(repr(sys.stdin.read()), os.environ['GIT_TERMINAL_PROMPT'])"
    assert ns["_run"]([sys.executable, "-c", code], log) == 0
    assert "'' 0" in log.text, log.text


# ---- 11: ready messages -----------------------------------------------------
@test
def environment_ready_needs_every_step():
    e = Env()
    e.install_comfy()
    e["checkout_comfy"] = lambda ref, log: True
    e.run_hook = lambda cmd, log: 1 if "install" in cmd else 0
    e["bootstrap_env"](False, e.log)
    assert "Environment ready" not in e.log.text and "ComfyUI requirements" in e.log.text
    e2 = Env()
    e2.run_hook = lambda cmd, log: 128 if "clone" in cmd else 0
    e2["bootstrap_env"](False, e2.log)
    assert "Environment ready" not in e2.log.text and "clone ComfyUI" in e2.log.text


@test
def requirements_pass_names_what_failed():
    e = Env()
    pack = e.drive_dir / "custom_nodes" / "badpack"
    pack.mkdir()
    (pack / "requirements.txt").write_text("x\n")
    e.run_hook = lambda cmd, log: 1
    e["install_all_reqs"]({"node_packs": [{"name": "badpack"}]}, e.log)
    assert "Requirements pass complete" not in e.log.text and "failed: badpack" in e.log.text


# ---- 5, 9, 13: launch -------------------------------------------------------
@test
def launch_without_comfyui_stops_before_anything_slow():
    e = Env()
    slow = []
    e["PREWARM_ENABLED"] = True
    e["prewarm_drive"] = lambda *a, **k: slow.append(1) or {"timed_out": False}
    e.fake_boot(exit_code=1)
    e.launch()
    assert not slow and e.statuses[-1] == "error" and "Bootstrap" in e.log.text, e.log.text


@test
def a_launch_exception_ends_in_error_not_starting():
    e = Env()
    e.install_comfy()

    def popen(*a, **k):
        raise PermissionError("nope")

    e["subprocess"] = types.SimpleNamespace(Popen=popen, PIPE=-1, STDOUT=-2)
    e.launch()
    assert e.statuses[-1] == "error" and "nope" in e.log.text


@test
def launch_closes_its_log_handle_and_reaches_running():
    e = Env()
    e.install_comfy()
    e.fake_boot()
    urls = e.launch()
    assert e.statuses[-1] == "running" and e.parent_log_handle.closed
    assert urls[-1] == e.pinggy.tunnels[0].urls


@test
def interrupting_the_boot_stops_the_half_started_server():
    e = Env()
    e.install_comfy()
    e.fake_boot(interrupt=True)
    e.launch()
    assert e.statuses[-1] == "stopped" and e["COMFY_PROC"] is None and e.proc.code is not None
    assert not e.pinggy.calls


@test
def a_cut_short_prewarm_is_continued_and_installs_clear_the_flag():
    e = Env()
    e.install_comfy()
    e["PREWARM_ENABLED"] = True
    cut = [True, False]
    ran = []
    e["prewarm_drive"] = lambda *a, **k: ran.append(1) or {"timed_out": cut[len(ran) - 1]}
    e.fake_boot(exit_code=1)
    e.launch()
    assert not e["_PREWARM_DONE"]
    e["COMFY_PROC"] = None
    e.launch()
    assert len(ran) == 2 and e["_PREWARM_DONE"].get("done")
    e["_pip_target"](["zz"], e.log)
    assert not e["_PREWARM_DONE"]


# ---- 14 and pack names ------------------------------------------------------
@test
def diffusion_models_folder_exists_and_is_suggested():
    e = Env()
    assert (e.drive_dir / "models" / "diffusion_models").is_dir()
    assert "diffusion_models" in e["MODEL_DIRS"]


@test
def added_pack_names_strip_only_a_trailing_git_and_are_unique():
    e = Env(cells=3, config={"node_packs": []})
    before = len(e["cfg"]["node_packs"])
    for url in ("https://h/o/my.github-nodes.git", "https://h/o/my.github-nodes/"):
        e["packs_custom"].value = url
        e["packs_add"].click()
    added = e["cfg"]["node_packs"][before:]
    assert [p["name"] for p in added] == ["my.github-nodes"], added


@test
def every_panel_callback_runs():
    """Fire each button and observer once: a name used before it exists shows here."""
    e = Env(cells=3)
    e.fake_boot()
    e.install_comfy()
    logs = [v for v in e.ns.values() if type(v).__name__ == "LogBox"]
    e["model_file"].value, e["model_url"].value = "a.pth", "https://x/a.pth"
    e["packs_custom"].value = "https://h/o/extra"
    names = [n for n, v in e.ns.items() if type(v).__name__ == "Button" and n != "_b"]
    for name in ["env_btn", "launch_btn", "restart_btn", "check_btn", "reconnect_btn", "stop_btn"] + names:
        if name == "restart_btn":
            e["_orphan_comfy_pids"] = lambda: []
        e["time"] = types.SimpleNamespace(sleep=lambda s: setattr(e, "port", False),
                                          time=__import__("time").time,
                                          monotonic=__import__("time").monotonic,
                                          strftime=__import__("time").strftime)
        e[name].click()
    for name, value in list(e.ns.items()):
        if isinstance(value, Widget) and value._observers:
            old = value.value
            value.value = (not old) if isinstance(old, bool) else (old + 10 if isinstance(old, int)
                                                                  else f"{old}x")
    for box in (e["packs_box"].children[0], e["models_box"]):
        row = [c for c in box.children if type(c).__name__ == "HBox"][-1]
        row.children[0].value = not row.children[0].value
        row.children[-1].click()
    text = "".join(box.w.value for box in logs)
    for bad in ("NameError", "AttributeError", "TypeError", "UnboundLocalError"):
        assert bad not in text, text[:2000]


# ---- 6, 7, 8, 9, 12: the panel ----------------------------------------------
def running(e, tunnel=True):
    e["COMFY_PROC"], e.port = FakeProc(), True
    e["os"] = _OsProxy()
    if tunnel:
        e["ensure_tunnel"]("", e.log, lambda u: None)
    if "refresh_status" in e.ns:
        e["refresh_status"]()


@test
def the_token_is_masked_redacted_and_still_saved():
    token = "tok_SECRET_123456"
    e = Env(cells=3, config={"tunnel": {"pinggy_token": token}})
    assert token not in e["cfg_view"].value
    e["pip_text"].value = "x"
    assert token not in e["cfg_view"].value
    assert json.loads(e.config_path.read_text())["tunnel"]["pinggy_token"] == token
    e.pinggy.errors = [RuntimeError(f"token {token} is already active")]
    e["ensure_tunnel"](token, e["launch_log"], e["set_url"])
    e["launch_log"].flush()
    shown = e["launch_log"].w.value
    assert token not in shown and "already active" in shown


@test
def reset_takes_two_clicks_backs_up_and_clears_the_token():
    for remember in (True, False):
        token = "tok_SECRET_123456"
        e = Env(cells=3, config={"tunnel": {"pinggy_token": token, "remember_token": remember},
                                 "settings": {"require_password": True}, "extra_pip": "mine"})
        e["cfg_reset"].click()
        assert e["cfg"]["extra_pip"] == "mine" and "password OFF" in e["reset_note"].value
        e["cfg_cancel"].click()
        e["cfg_reset"].click()
        assert e["cfg"]["extra_pip"] == "mine", "cancel must disarm"
        e["cfg_reset"].click()
        saved = json.loads(e.config_path.read_text())
        assert saved["extra_pip"] != "mine" and saved["tunnel"] == {}, remember
        assert "Secrets were not touched" in e["reset_note"].value
        assert token not in (e.drive_dir / "launcher_config.json.bak").read_text()
        assert e["pw_on"].value is False
        backups = list(e.drive_dir.glob("launcher_config.json.before-reset-*"))
        assert backups and json.loads(backups[0].read_text())["extra_pip"] == "mine"
        assert token not in backups[0].read_text()


@test
def status_shows_exit_dead_tunnel_and_can_reconnect():
    e = Env(cells=3)
    running(e)
    assert "RUNNING" in e["status_html"].value and "NO TUNNEL" not in e["status_html"].value
    assert not e["stop_btn"].disabled and e["launch_btn"].disabled
    assert "60 minutes" in e["url_html"].value and "no password" in e["url_html"].value
    e.pinggy.tunnels[-1].active = False
    e["check_btn"].click()
    assert "NO TUNNEL" in e["status_html"].value and "href" not in e["url_html"].value
    proc = e["COMFY_PROC"]
    e["reconnect_btn"].click()
    assert len(e.pinggy.tunnels) == 2 and e["COMFY_PROC"] is proc and proc.code is None
    assert "href='https://" in e["url_html"].value
    proc.code, e.port = 1, False
    e["fe_on"].value = True                 # any launch-panel interaction re-checks
    assert "EXITED" in e["status_html"].value and not e["launch_btn"].disabled


@test
def a_tunnel_object_that_says_nothing_is_unknown():
    e = Env()
    e["TUNNEL"] = object()
    assert e["tunnel_state"]() == "unknown"


@test
def rerunning_the_backend_keeps_the_tunnel_closable():
    e = Env()
    running(e)
    tunnel = e.pinggy.tunnels[-1]
    saved = sysconfig.get_path, site.getsitepackages, list(sys.path)
    sysconfig.get_path, site.getsitepackages = (lambda *a, **k: str(e.root)), (lambda: [])
    try:
        with contextlib.redirect_stdout(io.StringIO()):
            exec(cell_sources()[1], e.ns)
    finally:
        sysconfig.get_path, site.getsitepackages = saved[:2]
        sys.path[:] = saved[2]
    e["_kill_tunnel"](e.log)
    assert tunnel.stopped


@test
def a_rerun_panel_shows_an_orphaned_server():
    e = Env()
    e.port = True
    state, detail = e["probe_status"]()
    assert state == "no_tunnel" and "re-run" in detail


@test
def keep_alive_is_gone_and_an_old_setting_is_dropped():
    e = Env(cells=3, config={"settings": {"keep_alive": True}, "extra_pip": "mine"})
    assert "keep_alive" not in e["cfg"]["settings"] and e["cfg"]["extra_pip"] == "mine"
    assert not {"keep_on", "keep_note", "keep_alive_loop", "KEEPALIVE_POLL_S"} & set(e.ns)
    e["pip_text"].value = "save"
    assert "keep_alive" not in e.config_path.read_text()


# ---- cell 4: the owner's keep-alive loop ------------------------------------
def run_cell4(ns, sleep=None):
    """Execute cell 4 in `ns` with time.sleep replaced. Returns what it printed."""
    time_module = __import__("time")
    real, time_module.sleep = time_module.sleep, sleep or (lambda s: None)
    out = io.StringIO()
    try:
        with contextlib.redirect_stdout(out):
            exec(compile(cell_sources()[3], "cell4", "exec"), ns)
    finally:
        time_module.sleep = real
    return out.getvalue()


@test
def cell_four_finishes_at_once_when_nothing_runs():
    assert cell_sources()[3].startswith(
        '#@title ⏳ Keep Colab active (run after Launch) { display-mode: "form" }')
    slept = []
    out = run_cell4(Env().ns, slept.append)
    assert out == "ComfyUI isn't running: press Launch first, then run this cell\n" and not slept
    assert "Run the cells above first" in run_cell4({}, slept.append) and not slept


@test
def cell_four_waits_until_comfyui_stops():
    e = Env()
    e["COMFY_PROC"] = proc = FakeProc()
    slept = []

    def sleep(seconds):
        slept.append(seconds)
        if len(slept) == 3:
            proc.code = 0

    assert run_cell4(e.ns, sleep) == "ComfyUI stopped\n" and slept == [30, 30, 30]


@test
def interrupting_cell_four_leaves_comfyui_and_the_tunnel_alone():
    e = Env()
    running(e)
    proc, tunnel = e["COMFY_PROC"], e["TUNNEL"]

    def sleep(seconds):
        raise KeyboardInterrupt

    out = run_cell4(e.ns, sleep)
    assert out == "Stopped keeping Colab active. ComfyUI is still running.\n", out
    assert e["COMFY_PROC"] is proc and proc.code is None
    assert e["TUNNEL"] is tunnel and not tunnel.stopped


@test
def comfyui_is_started_outside_the_interrupt_signal():
    e = Env()
    e.install_comfy()
    e.fake_boot()
    seen = {}
    popen = e["subprocess"].Popen
    e["subprocess"].Popen = lambda argv, **kw: seen.update(kw) or popen(argv, **kw)
    e.launch()
    assert seen["start_new_session"] is True


# ---- ⓘ help -----------------------------------------------------------------
@test
def every_help_row_is_built_the_same_way():
    e = Env(cells=3)
    boxes = [w for w in e["sec_launch"].children if "cc-helpbox" in w.classes]
    assert len(boxes) == 3
    for box in boxes:
        row, body = box.children
        fields, icon = row.children
        assert "cc-helprow" in row.classes and "cc-helptext" in body.classes
        assert "cc-helpicon" in icon.classes and "cc-helpfields" in fields.classes
        for part in ("closest('.cc-helpbox')", "role='button'", "tabindex='0'", "aria-label=",
                     "onkeydown="):
            assert part in icon.value, (part, icon.value)
    css = e["CSS"]
    assert "cc-pop" not in css and ".cc-helpbox.cc-open > .cc-helptext" in css


@test
def stop_is_disabled_while_starting_and_queued_clicks_are_ignored():
    e = Env(cells=3)
    e["set_status"]("starting")
    assert e["stop_btn"].disabled and e["launch_btn"].disabled and e["restart_btn"].disabled
    running(e)
    proc = e["COMFY_PROC"]
    e["STALE_CLICK_S"] = 60
    e["_busy"]["ended"] = e["_time"].monotonic()      # a job has only just ended
    e["stop_btn"].click()
    assert proc.code is None and e["COMFY_PROC"] is proc
    e["_busy"]["ended"] -= 61
    e.port = False                                    # the server lets go of :8188
    e["stop_btn"].click()
    assert proc.code is not None and "STOPPED" in e["status_html"].value


# ---- tunnel password --------------------------------------------------------
PASSWORD = "s3cret-Passw0rd"


def connect(e, user="comfy", token="t0ken-abcdef"):
    urls = []
    ok = e["ensure_tunnel"](token, e.log, urls.append, user)
    return ok, [u for u in urls if u]


@test
def password_off_keeps_the_same_tunnel_arguments():
    e = Env()
    e.secrets.value = AssertionError("must not be read")
    ok, _ = connect(e, user=None)
    assert ok and e.pinggy.calls == [{"forwardto": "localhost:8188", "token": "t0ken-abcdef",
                                      "force": True}]


@test
def password_on_passes_basicauth_and_verifies():
    e = Env()
    e.secrets.value = PASSWORD
    ok, urls = connect(e)
    assert ok and urls and not e.pinggy.tunnels[-1].stopped and e["TUNNEL_PROTECTED"]
    assert e.pinggy.calls[-1] == {"forwardto": "localhost:8188", "token": "t0ken-abcdef",
                                  "basicauth": {"comfy": PASSWORD}, "force": True}
    assert PASSWORD not in e.log.text


@test
def the_force_fallback_keeps_basicauth_or_refuses():
    e = Env()
    e.secrets.value = PASSWORD
    e.pinggy.errors = [TypeError("unexpected keyword argument 'force'")]
    ok, _ = connect(e)
    assert ok and e.pinggy.calls[-1]["basicauth"] == {"comfy": PASSWORD}
    assert "force" not in e.pinggy.calls[-1]
    e = Env()
    e.secrets.value = PASSWORD
    e.pinggy.errors = [TypeError("force"), TypeError("unexpected keyword argument 'basicauth'")]
    ok, urls = connect(e)
    assert not ok and not urls and e["TUNNEL"] is None and not e.pinggy.tunnels
    assert all("basicauth" in c for c in e.pinggy.calls) and "basicauth" in e.log.text


@test
def every_credential_problem_opens_no_tunnel_and_keeps_comfy():
    for secret, user in [(None, "comfy"), (NotebookAccessError("x"), "comfy"), ("", "comfy"),
                         ("   ", "comfy"), ("a:b-secret", "comfy"), (PASSWORD, "a:b"),
                         (PASSWORD, ""), (TimeoutError("x"), "comfy"), (ImportError("x"), "comfy")]:
        e = Env()
        e.secrets.value = secret
        running(e, tunnel=False)
        e["ensure_tunnel"]("", e.log, lambda u: None)          # an open, unprotected one
        previous = e.pinggy.tunnels[-1]
        e.pinggy.calls.clear()
        ok, urls = connect(e, user)
        assert not ok and not urls and not e.pinggy.calls, (secret, user)
        assert previous.stopped and e["TUNNEL"] is None, (secret, user)
        assert "✗ no tunnel" in e.log.text and e["COMFY_PROC"].code is None
        if isinstance(secret, str) and secret.strip():
            assert secret not in e.log.text


@test
def only_a_401_counts_as_protected():
    for status, ok_expected, words in [
        (401, True, "enforced"), (200, False, "WITHOUT"), (204, False, "WITHOUT"),
        (403, False, "inconclusive"), (302, False, "inconclusive"), (502, False, "inconclusive"),
        (OSError("unreachable"), False, "inconclusive"),
    ]:
        e = Env()
        e.secrets.value, e.status = PASSWORD, status
        ok, urls = connect(e)
        assert ok is ok_expected and bool(urls) is ok_expected, (status, e.log.text)
        assert e.pinggy.tunnels[-1].stopped is not ok_expected, status
        assert (e["TUNNEL"] is None) is not ok_expected
        assert words in e.log.text, (status, e.log.text)


@test
def an_interrupted_check_closes_the_tunnel():
    e = Env()
    e.secrets.value, e.status = PASSWORD, KeyboardInterrupt()
    try:
        connect(e)
    except KeyboardInterrupt:
        pass
    assert e.pinggy.tunnels[-1].stopped and e["TUNNEL"] is None


@test
def the_password_never_reaches_config_logs_or_widgets():
    e = Env(cells=3)
    e.secrets.value = PASSWORD
    running(e, tunnel=False)
    e["pw_on"].value = True
    e["reconnect_btn"].click()
    assert e.pinggy.calls[-1]["basicauth"] == {"comfy": PASSWORD}
    assert "no password" not in e["url_html"].value
    e.pinggy.errors = [RuntimeError(f"bad config {{'comfy': '{PASSWORD}'}}")]
    e["reconnect_btn"].click()
    e["pip_text"].value = "save"
    e["launch_log"].flush()
    assert "tunnel failed" in e["launch_log"].w.value
    for path in e.drive_dir.glob("launcher_config*"):
        assert PASSWORD not in path.read_text(), path
    for name, value in e.ns.items():
        if isinstance(value, Widget):
            assert PASSWORD not in str(value.value), name
        elif type(value).__name__ == "LogBox":
            assert PASSWORD not in value.w.value, name
    assert json.loads(e.config_path.read_text())["settings"]["require_password"] is True


@test
def changing_the_password_setting_says_reconnect():
    e = Env(cells=3)
    running(e)
    e["pw_on"].value = True
    assert "Reconnect tunnel" in e["pw_note"].value
    assert "no password" in e["url_html"].value        # the open tunnel still has none
    e.secrets.value = PASSWORD
    e["reconnect_btn"].click()
    assert not e["pw_note"].value and "no password" not in e["url_html"].value


@test
def the_password_check_sends_nothing_and_follows_no_redirect():
    seen = []

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            seen.append((self.path, self.headers.get("Authorization")))
            status = {"/401": 401, "/302": 302}.get(self.path, 200)
            self.send_response(status)
            if status == 302:
                self.send_header("Location", "/200")
            self.send_header("Content-Length", "0")
            self.end_headers()

        def log_message(self, *a):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    ns = {}
    source = cell_sources()[1]
    body = source[source.index("def _http_status"):source.index("def _https_url")]
    exec(body, ns)
    saved = {k: os.environ.pop(k) for k in list(os.environ) if k.lower().endswith("_proxy")}
    try:
        base = f"http://127.0.0.1:{server.server_address[1]}"
        assert [ns["_http_status"](base + p, 5) for p in ("/401", "/200", "/302")] == [401, 200, 302]
    finally:
        os.environ.update(saved)
        server.shutdown()
        server.server_close()
    assert [p for p, _ in seen] == ["/401", "/200", "/302"] and all(a is None for _, a in seen)


# ---- the pinggy token lives in Colab Secrets --------------------------------
SAVED, SECRET = "savedTok_111111", "secretTok_222222"


def old_config(token=SAVED, remember=True):
    return {"tunnel": {"pinggy_token": token, "remember_token": remember},
            "extra_pip": "mine", "settings": {"tail_lines": 77}, "unknown_key": {"keep": [1]}}


def widget_text(e):
    out = []
    for name, value in e.ns.items():
        if isinstance(value, Widget):
            out.append(str(value.value))
        elif type(value).__name__ == "LogBox":
            out.append(value.w.value)
    return "\n".join(out)


def clicked_token(e):
    """Press Reconnect on a running server; the token pinggy was given."""
    running(e, tunnel=False)
    e["reconnect_btn"].click()
    e["launch_log"].flush()
    return e.pinggy.calls[-1]["token"]


@test
def token_priority_is_secret_saved_none():
    for secrets, config, expected, source in [
        ({"PINGGY_TOKEN": SECRET + "\n"}, old_config(), SECRET, "PINGGY_TOKEN secret"),
        ({}, old_config(), SAVED, "old config"),
        ({}, None, "", "none (free tunnel)"),
    ]:
        e = Env(cells=3, secrets=secrets, config=config)
        assert clicked_token(e) == expected, source
        assert source in e["launch_log"].w.value, e["launch_log"].w.value
        for token in (SAVED, SECRET):
            assert token not in widget_text(e), (source, token)
        assert ("60 minutes" in e["url_html"].value) is (not expected)


@test
def there_is_no_token_field_and_the_note_hides_when_empty():
    e = Env(cells=3, secrets={"PINGGY_TOKEN": SECRET})
    assert "pinggy_token" not in e.ns and "pinggy_remember" not in e.ns
    assert e["token_note"].layout.display == "none" and not e["token_note"].value
    assert not [w for w in e["sec_launch"].children if "PINGGY_TOKEN" in str(w.value)]
    e = Env(cells=3, config=old_config())
    assert e["token_note"].layout.display == "" and e["token_note"].value
    clicked_token(e)
    e["pip_text"].value = "save now"
    for path in e.drive_dir.glob("launcher_config*"):
        assert SECRET not in path.read_text(), path


@test
def migration_removes_only_the_token_from_both_files():
    for secret in (SAVED, SECRET):
        other = dict(old_config(), extra_pip="older")
        e = Env(cells=3, secrets={"PINGGY_TOKEN": secret}, config=old_config(), bak=other)
        for path, want in ((e.config_path, old_config()), (Path(f"{e.config_path}.bak"), old_config())):
            saved = json.loads(path.read_text())
            want["tunnel"] = {}
            assert saved == want, (path, saved)
        note = e["token_note"].value
        assert "Removed the pinggy token" in note and ("DIFFERENT" in note) is (secret != SAVED)
        assert SAVED not in widget_text(e) and SECRET not in widget_text(e)
        assert not list(e.drive_dir.glob("*.tmp"))
        e["pip_text"].value = "later save"
        assert SAVED not in e.config_path.read_text()


@test
def migration_waits_for_a_readable_secret():
    for secret, warns in [(None, False), ("", True), ("  ", True),
                          (NotebookAccessError("x"), True), (TimeoutError("x"), True),
                          (RuntimeError("leaky " + SECRET), True)]:
        e = Env(cells=3, secrets={"PINGGY_TOKEN": secret} if secret is not None else {},
                config=old_config())
        assert json.loads(e.config_path.read_text())["tunnel"]["pinggy_token"] == SAVED, secret
        note = e["token_note"].value
        assert "PINGGY_TOKEN" in note and str(e.config_path) in note and "re-run" in note
        assert SAVED not in widget_text(e) and SECRET not in widget_text(e), secret
        assert ("PINGGY_TOKEN:" in note) is warns, (secret, note)
        assert clicked_token(e) == SAVED


@test
def no_secret_and_nothing_saved_is_quiet_but_a_denial_is_not():
    e = Env(cells=3)
    assert not e["token_note"].value
    assert clicked_token(e) == "" and "⚠ couldn't" not in e["launch_log"].w.value
    e = Env(cells=3, secrets={"PINGGY_TOKEN": NotebookAccessError("x")})
    assert "Notebook access" in e["token_note"].value
    assert clicked_token(e) == ""
    shown = e["launch_log"].w.value
    assert "Notebook access" in shown and "expires after about 60 minutes" in shown


@test
def the_panel_renders_outside_colab():
    for config in (None, old_config()):
        e = Env(cells=3, config=config, colab_secrets=False)
        assert "outside Colab" in e["token_note"].value and "panel" in e.ns
        assert clicked_token(e) == (SAVED if config else "")


@test
def secrets_are_read_by_the_panel_cell_not_by_the_button():
    for secrets in ({"PINGGY_TOKEN": SECRET, "COMFY_PASSWORD": "pw-one-111"}, {"COMFY_PASSWORD": "pw-one-111"}):
        e = Env(cells=3, secrets=secrets, config={"settings": {"require_password": True}})
        assert sorted(e.secrets.calls) == ["COMFY_PASSWORD", "OPENROUTER_API_KEY", "PINGGY_TOKEN"]
        e.secrets.calls.clear()
        clicked_token(e)
        assert not e.secrets.calls, e.secrets.calls
        assert e.pinggy.calls[-1]["basicauth"] == {"comfy": "pw-one-111"}
    e = Env(cells=3)                              # box off: the password isn't read
    assert e.secrets.calls == ["PINGGY_TOKEN", "OPENROUTER_API_KEY"]
    e.secrets.value = "pw-late-222"               # ticked later: read at first connect
    e["pw_on"].value = True
    clicked_token(e)
    e["reconnect_btn"].click()
    assert e.secrets.calls.count("COMFY_PASSWORD") == 1


OR_KEY = "sk-or-v1-TESTONLY0123456789"


def launched_env(e):
    """(argv, environment) ComfyUI is started with."""
    e.install_comfy()
    e.fake_boot()
    seen = {}
    popen = e["subprocess"].Popen
    e["subprocess"].Popen = lambda argv, **kw: seen.update(kw, argv=argv) or popen(argv, **kw)
    e["launch_btn"].click()
    e["launch_log"].flush()
    return seen["argv"], seen["env"]


@test
def the_openrouter_key_reaches_comfyui_and_nothing_else():
    e = Env(cells=3, secrets={"OPENROUTER_API_KEY": OR_KEY + "\n"})
    e.secrets.calls.clear()
    argv, env = launched_env(e)
    assert env["OPENROUTER_API_KEY"] == OR_KEY
    assert not any(OR_KEY in part for part in argv) and "OPENROUTER_API_KEY" not in e.secrets.calls
    shown = widget_text(e) + e["launch_log"].w.value + json.dumps(e["cfg"])
    assert OR_KEY not in shown and "from the OPENROUTER_API_KEY secret" in e["launch_log"].w.value
    for path in e.root.rglob("*"):
        assert not path.is_file() or OR_KEY.encode() not in path.read_bytes(), path
    assert OR_KEY not in e["redact"](f"x {OR_KEY} y")


@test
def without_the_openrouter_secret_comfyui_still_starts():
    for value, warns in [(None, False), ("", True), (NotebookAccessError(OR_KEY), True)]:
        e = Env(cells=3, secrets={} if value is None else {"OPENROUTER_API_KEY": value})
        _, env = launched_env(e)
        assert env.get("OPENROUTER_API_KEY") == os.environ.get("OPENROUTER_API_KEY")
        assert ("OPENROUTER_API_KEY" in e["token_note"].value) is warns, value
        assert OR_KEY not in e["token_note"].value + e["launch_log"].w.value


def rerun_panel(e):
    exec(compile(cell_sources()[2], "cell3", "exec"), e.ns)
    e["STALE_CLICK_S"] = 0


@test
def a_rerun_forgets_a_removed_or_denied_password():
    for gone in (None, NotebookAccessError("x"), ""):
        e = Env(cells=3, secrets={"COMFY_PASSWORD": "pw-one-111"},
                config={"settings": {"require_password": True}})
        clicked_token(e)
        first = e.pinggy.tunnels[-1]
        e.secrets.value = gone
        rerun_panel(e)
        e.pinggy.calls.clear()
        e["reconnect_btn"].click()
        e["launch_log"].flush()
        assert not e.pinggy.calls and first.stopped and e["TUNNEL"] is None, gone
        assert "no tunnel" in e["launch_log"].w.value
        assert "Tunnel password" in e["token_note"].value
        e.secrets.value = "pw-two-222"
        e["reconnect_btn"].click()
        assert e.pinggy.calls[-1]["basicauth"] == {"comfy": "pw-two-222"}


@test
def copies_that_still_hold_a_token_are_named_not_touched():
    raw = '{"tunnel": {"pinggy_token": "' + SAVED + '"'            # damaged
    e = Env(cells=3, raw_config=raw, bak=old_config(), secrets={"PINGGY_TOKEN": SECRET})
    damaged = list(e.drive_dir.glob("*.damaged-*"))
    assert damaged and damaged[0].read_text() == raw
    assert str(damaged[0]) in e["token_note"].value and SAVED not in e["token_note"].value
    assert SAVED not in e.config_path.read_text()
    assert SAVED not in Path(f"{e.config_path}.bak").read_text()
    rerun_panel(e)                                     # still named next time
    assert str(damaged[0]) in e["token_note"].value


@test
def every_token_source_is_redacted():
    for secrets, config, token in [
        ({"PINGGY_TOKEN": SECRET}, None, SECRET), ({}, old_config(), SAVED),
    ]:
        e = Env(cells=3, secrets=secrets, config=config)
        e.pinggy.errors = [RuntimeError(f"token {token} is already active")]
        running(e, tunnel=False)
        e["reconnect_btn"].click()
        e["launch_log"].flush()
        assert "already active" in e["launch_log"].w.value and token not in widget_text(e)


# ---- the recovery cell ------------------------------------------------------
def run_recovery(secret, config, pinggy_error=None):
    e = Env(secrets={"PINGGY_TOKEN": secret} if secret is not None else {})
    path = REPO / "colab" / "colab_recovery_cells.py"
    if os.environ.get("RECOVERY_SRC"):
        path = Path(os.environ["RECOVERY_SRC"])
    _, cells = build_colab_md.split_cells(path.read_text(encoding="utf-8").splitlines(True))
    cfg = e.root / "recovery_config.json"
    if config is not None:
        cfg.write_text(json.dumps(config))
    source = "\n".join(cells[0]["body"]).replace(
        '"/content/drive/MyDrive/ComfyUI/launcher_config.json"', repr(str(cfg)))
    if pinggy_error:
        e.pinggy.errors = [pinggy_error]
    real_sleep, time_module = __import__("time").sleep, __import__("time")
    time_module.sleep = lambda s: None
    out = io.StringIO()
    try:
        with contextlib.redirect_stdout(out):
            exec(compile(source, "recovery", "exec"), {"__name__": "recovery"})
    finally:
        time_module.sleep = real_sleep
    return e.pinggy.calls, out.getvalue()


@test
def recovery_uses_the_secret_then_the_config():
    for secret, config, token, words in [
        (SECRET, old_config(), SECRET, "PINGGY_TOKEN secret"),
        (None, old_config(), SAVED, "launcher config"),
        (NotebookAccessError("x"), old_config(), SAVED, "Notebook access"),
        (SECRET, None, SECRET, "PINGGY_TOKEN secret"),
        (None, {"tunnel": {}}, None, "no pinggy token"),
        (None, None, None, "no pinggy token"),
    ]:
        calls, out = run_recovery(secret, config)
        assert [c["token"] for c in calls] == ([token] if token else []), (secret, config, out)
        assert words in out and SECRET not in out and SAVED not in out, out
    calls, out = run_recovery(SECRET, None, RuntimeError(f"bad token {SECRET}"))
    assert "force-release failed" in out and SECRET not in out


def main() -> int:
    failed = 0
    for fn in TESTS:
        out = io.StringIO()
        try:
            with contextlib.redirect_stdout(out):
                fn()
            print(f"ok    {fn.__name__}")
        except BaseException as e:
            failed += 1
            where = traceback.extract_tb(e.__traceback__)[-1]
            print(f"FAIL  {fn.__name__}: {type(e).__name__} at line {where.lineno}: {str(e)[:300]}")
    print(f"\n{len(TESTS) - failed} passed, {failed} failed")
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
