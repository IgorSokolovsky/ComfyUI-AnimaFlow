"""The streamed downloader (docs/lora-loader-design.md §2 item 2, §9) --
destination resolution + filename/subfolder sanitisation, the actual
`.part`-then-atomic-rename stream, and a FIFO queue with bounded
concurrency (default 1) plus progress + cancel. Stdlib `urllib` only, no torch/comfy import (`folder_paths`
is reached only indirectly, via `local._model_dirs`, itself lazy).

🔒 This module is the pack's first code that WRITES a file to disk from a
remote source (docs/lora-loader-design.md's M2 brief) -- every function here
treats every input as hostile: `kind` goes through the SAME whitelist
`kinds.folder_for_kind` already enforces for local paths; `subfolder` is
untrusted user input, rejected for traversal/absolute paths/Windows
separators and re-checked against the configured root via `local.
_is_path_under` (reusing that guard, not writing a second one, per the M2
brief); the `filename` a remote server hands back is untrusted too,
sanitised to a bare name with an expected model extension; and the URL we're
told to fetch is validated HTTPS + a known Civitai host before the FIRST
request, with every REDIRECT hop re-validated for scheme + SSRF-shaped host
safety before it's followed (`_SafeRedirectHandler`/`_is_safe_redirect`).

§9's "never register as installed" guarantee: `stream_download` writes ONLY
to `<dest_path>.part` while the transfer is in flight, and reaches
`os.replace(part_path, dest_path)` -- the atomic rename -- on the SOLE
success path. `destination_exists` (what `api.py`'s search/download-start
routes call to decide "already on disk") only ever `os.path.isfile`s
`dest_path` itself, never the `.part` file, so a cancelled, failed, or
crashed-mid-stream download is invisible to that check by construction, not
by a case the code happens to also handle.

🔒 2026-07-30 fix: reaching the rename used to be gated on nothing but "the
socket stopped sending bytes" -- indistinguishable from a genuinely complete
transfer, so a short read (dropped connection, flaky link) or a wrong-content
body (an HTML error/login page) got renamed over `dest_path` and reported
`"ok"` anyway. `stream_download` now runs two integrity gates immediately
before that same rename -- a `Content-Length` length check, then (for a
`.safetensors`/`.sft` destination) a safetensors-header sanity check via
`local.is_valid_safetensors_header` -- and only reaches `os.replace` if both
pass, closing the hole without changing where the guarantee itself lives.

🔒 2026-07-30 fix #2 (confirmed live: a gated LoRA landed as a 10 KB file
whose bytes were Civitai's OWN "Civitai Login" HTML page): the two gates
above run AFTER the full body has already been read and written to `.part`,
and neither one is a real fix for THIS shape of failure -- Civitai answered
with a plain `200`, not a `401`/`403`, so `_http_error_result` never even
runs; the page carried a correct `Content-Length` *for itself*, so the
length gate agreed exactly; and the safetensors-header gate below DID stop
the file landing, but reported `"corrupt"` -- true in the narrowest sense
(it isn't a valid safetensors file) but actively misleading, since the real
problem is "you're not logged in," not "the download broke." `stream_download`
now checks the response's `Content-Type` BEFORE writing a single byte: an
`html` media type is never a valid model file, full stop, so this is
reported as `"key_required"` (the SAME reason a confirmed 401/403 body
produces, `_is_key_required_body`/`_http_error_result`) with NO `.part` file
ever created for this path -- see `_is_html_content_type`/
`_html_login_page_result` below.

**Console logging** (task: "wire the model browser into the pack's existing
console-logging setting"): `stream_download` is now a thin logging wrapper
(`debug`: resolved request URL + a failure's own reason/message/bytes;
`summary`: exactly one file/status/bytes/duration line per download,
whatever the outcome) over `_stream_download_core`, which is this module's
entire pre-existing transfer logic, UNCHANGED -- see that function's own
docstring for the actual streaming/integrity-gate behaviour, still
documented there rather than here. `fetch_preview_image`/
`finalize_successful_download` gained the same kind of lines for the
preview-image side (candidate URL at `debug`; `saved`/`skipped`/`failed`
at `summary`). Every new log call goes through `logs.log_summary`/
`logs.log_debug` (never raise, `off` does zero work) and `logs.redact_url`
for any URL (strips a `?token=...` API key before it's ever formatted into
a string) -- see `logs.py`'s own module docstring for the full contract.
"""
from __future__ import annotations

import collections
import contextlib
import errno
import functools
import http.client
import inspect
import ipaddress
import json
import logging
import math
import os
import re
import socket
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from typing import Any, Callable, Dict, List, Optional

from . import civitai_client
from . import civitai_parse
from . import hashing
from . import local
from . import logs as logs_mod
from . import segmented
from . import sidecar
from . import staging as staging_mod
from .kinds import folder_for_kind

# One logger for the whole feature (`logs.py`'s own docstring).
_logger = logging.getLogger(logs_mod.LOGGER_NAME)

# Real LoRAs are tens-hundreds of MB; a checkpoint (M3's eventual `kind`) can
# be several GB. 20 GiB is a generous ceiling that still refuses a
# misconfigured/hostile URL (or a Civitai response lying about its own size)
# from filling a disk -- a hard cap per §9's "a hard size cap, and a
# readable refusal when a file exceeds it".
DEFAULT_MAX_DOWNLOAD_BYTES = 20 * 1024 * 1024 * 1024

_CHUNK_SIZE = 1024 * 1024  # 1 MiB -- same streaming granularity as `hashing.sha256_file`.

# A remote-supplied filename must resolve to one of these -- an "expected
# model extension" per the M2 brief's filename-sanitisation requirement.
# `.bin`/`.pt` are legacy PyTorch checkpoint saves still seen in the wild for
# older LoRAs; `.safetensors` is what the overwhelming majority of Civitai
# LoRAs (and this pack's own M1 preview/metadata code) already assume.
ALLOWED_MODEL_EXTENSIONS = frozenset({".safetensors", ".ckpt", ".pt", ".bin"})

# 🔒 2026-07-30 fix: the two suffixes `stream_download`'s post-download
# safetensors-header sanity check applies to -- `.sft` is an alternate
# extension for the exact same container format, seen in the wild alongside
# `.safetensors`; nothing else in `ALLOWED_MODEL_EXTENSIONS` (`.ckpt`/`.pt`/
# `.bin`) uses this header shape, so checking them would just be a false
# "corrupt" on a legitimate legacy pickle checkpoint.
_SAFETENSORS_DEST_SUFFIXES = (".safetensors", ".sft")


# ---------------------------------------------------------------------------
# Filename / subfolder sanitisation + destination resolution.
# ---------------------------------------------------------------------------


def sanitize_filename(name: Any) -> Optional[str]:
    """A remote-supplied (or client-supplied) filename -> a safe BARE
    filename with no directory component, or `None` for anything hostile:
    a non-string/empty value, any path separator (`/` or the Windows `\\`),
    a `..` sequence anywhere in it, an embedded NUL byte (`\x00` -- see
    below), a leading dot (hidden-file/relative tricks), or an extension
    outside `ALLOWED_MODEL_EXTENSIONS`. Never raises.

    🔒 2026-07-30 fix: a NUL byte used to pass every check here and reach
    `os.path.realpath` inside `local._is_path_under` (via
    `resolve_destination_path`), which raises `ValueError: embedded null
    character` -- uncaught, that propagated out of `download_start_impl`
    inside `run_in_executor` and broke `api.py`'s own "every route answers
    200 with a reason" contract. Rejected explicitly here (belt), with
    `local._is_path_under` also hardened to catch the `ValueError`
    (suspenders) so nothing downstream of either check can crash on one.
    """
    if not isinstance(name, str):
        return None
    if "\x00" in name:
        return None
    candidate = name.strip()
    if not candidate:
        return None
    if "/" in candidate or "\\" in candidate:
        return None
    if ".." in candidate:
        return None
    if candidate.startswith("."):
        return None
    # Belt-and-suspenders: `os.path.basename` should be a no-op given the
    # separator checks above, on every platform this runs on -- if it isn't,
    # something about `candidate` is stranger than expected, so refuse it
    # rather than trust a value that changed shape under inspection.
    if os.path.basename(candidate) != candidate:
        return None
    ext = os.path.splitext(candidate)[1].lower()
    if ext not in ALLOWED_MODEL_EXTENSIONS:
        return None
    return candidate


def validate_subfolder(subfolder: Any) -> Optional[str]:
    """A user-supplied destination subfolder (decision 1: "an editable
    folder, defaulting to `models/loras`... the user may supply a
    subfolder") -> a normalised, forward-slash subfolder string with no
    trailing slash, `""` for "no subfolder, use the kind's root", or `None`
    for anything hostile: a non-string, a Windows separator, an ABSOLUTE
    path (checked BEFORE any slash-stripping -- see below), or any
    `.`/`..`/empty path SEGMENT (covers `..`, `a/../b`, `a//b`, and a bare
    `.`).

    The absolute-path check runs on the value with only whitespace
    stripped, deliberately BEFORE a leading `/` could be stripped away --
    stripping first and checking after would silently turn a rejected
    `"/etc/passwd"` into an accepted `"etc/passwd"`, exactly the class of
    bug this function exists to not have. A single TRAILING slash (a
    harmless "detail/" typed with a trailing separator) is still tolerated.

    This is the CHEAP, unambiguous rejection pass; the actual traversal
    GUARANTEE is `resolve_destination_path`'s `local._is_path_under` check
    below, reusing that existing guard rather than writing a second one
    (per the M2 brief).

    🔒 2026-07-30 fix: also rejects an embedded NUL byte (`\x00`) -- see
    `sanitize_filename`'s own docstring for why (an uncaught
    `ValueError: embedded null character` out of `os.path.realpath`
    otherwise).
    """
    if subfolder is None:
        return ""
    if not isinstance(subfolder, str):
        return None
    if "\x00" in subfolder:
        return None
    if "\\" in subfolder:
        return None

    value = subfolder.strip()
    if value == "":
        return ""
    if os.path.isabs(value):
        return None

    if value.endswith("/") and len(value) > 1:
        value = value[:-1]
    if value == "":
        return ""

    parts = value.split("/")
    if any(part in ("", ".", "..") for part in parts):
        return None
    return value


def _installable_dirs(folder: str) -> List[str]:
    """The kind's configured directories a download may be WRITTEN to: every
    `local._model_dirs(folder)` entry except those inside ComfyUI's output
    directory. ComfyUI registers `output/<key>` under model keys so a
    saved/merged checkpoint is loadable, but `output/` holds generated
    artifacts (and is synced to Drive on some setups) -- not a place to
    install a multi-GB model.

    THE ONE PLACE this filtering happens: `destinations_for_kind` (what the
    client is shown) and `resolve_destination_path` (what a client `root_index`
    means) BOTH index this exact list, so the two can never disagree. The
    installed check (`installed_path`) deliberately does NOT use it: "where we
    may write" and "where a file may already be" are different questions, and
    a model already sitting in `output/checkpoints` must still read as
    installed.

    Containment is realpath-then-`commonpath` (`local._is_path_under`), not a
    string prefix, so `..` and symlinks can't dodge it. Fails OPEN: if the
    output directory can't be determined (older ComfyUI, a stub), or filtering
    would leave nothing, the UNFILTERED list is returned -- losing a
    destination is worse than offering one extra. A foreign
    `extra_model_paths.yaml` directory is never excluded."""
    dirs = local._model_dirs(folder)
    try:
        import folder_paths  # ComfyUI-only; lazy.

        out_dir = folder_paths.get_output_directory()
        if not isinstance(out_dir, str) or not out_dir:
            return dirs
        kept = [d for d in dirs if not local._is_path_under(d, out_dir)]
    except Exception:
        return dirs
    return kept or dirs


def destinations_for_kind(kind: object) -> List[Dict[str, Any]]:
    """`kind` -> every directory a download of that kind may be written to,
    as `[{"index": i, "path": <abs path>, "label": <basename>}, ...]` in
    `folder_paths` order (index 0 is the default `resolve_destination_path`
    uses; `output/` directories are excluded, see `_installable_dirs`). `[]`
    for an unwhitelisted kind (never touches `folder_paths`) or when the
    directories can't be determined.

    The SERVER owns these paths: the client only ever sends back an `index`
    into this list (`resolve_destination_path`'s `root_index`), never a path.
    """
    folder = folder_for_kind(kind)
    if folder is None:
        return []
    return [
        {"index": i, "path": root, "label": os.path.basename(os.path.normpath(root)) or root}
        for i, root in enumerate(_installable_dirs(folder))
    ]


def resolve_destination_path(kind: object, subfolder: Any, filename: Any, root_index: Any = 0) -> Optional[str]:
    """`(kind, subfolder, filename)` -> the real destination path a
    download would write to, or `None` if ANY of the three doesn't check
    out: an unwhitelisted `kind` (never touches `folder_paths`, same
    short-circuit as `local.resolve_model_path`), a hostile `filename`
    (`sanitize_filename`), a hostile `subfolder` (`validate_subfolder`), or
    a kind whose configured directories can't even be determined (fails
    CLOSED, same as `local.resolve_model_path`).

    The destination's ROOT is the kind's FIRST configured directory
    (`folder_paths.get_folder_paths(folder)[0]`, via `local._model_dirs`) --
    decision 1's "an editable folder, defaulting to `models/loras`": the
    first configured `loras` directory on a stock ComfyUI install IS
    `models/loras`, and this is the SAME "first configured directory"
    convention `folder_paths` itself uses as the default save location
    elsewhere in ComfyUI.

    The resulting path does NOT need to exist yet (a download's whole point
    is that it doesn't) -- what's guaranteed is that it resolves to
    somewhere INSIDE that root, verified with the exact same `local.
    _is_path_under` realpath-then-`commonpath` guard every other
    client-supplied path in this package goes through.
    """
    folder = folder_for_kind(kind)
    if folder is None:
        return None

    safe_name = sanitize_filename(filename)
    if safe_name is None:
        return None

    safe_subfolder = validate_subfolder(subfolder)
    if safe_subfolder is None:
        return None

    # `root_index` is CLIENT INPUT: only a real int (never a bool, which
    # `isinstance(True, int)` would let through) is accepted, and it fails
    # CLOSED when out of range rather than falling back to 0.
    if isinstance(root_index, bool) or not isinstance(root_index, int):
        return None

    roots = _installable_dirs(folder)  # SAME list as `destinations_for_kind`
    if not roots or not 0 <= root_index < len(roots):
        return None
    # The WRITE destination is the chosen root (default: the FIRST, the
    # `folder_paths` default-save convention) -- see `installed_path` for the
    # (different) question of what counts as already installed. The
    # containment guard runs against THAT root, never `roots[0]`.
    return _candidate_under_root(roots[root_index], safe_subfolder, safe_name)


def _candidate_under_root(root: str, safe_subfolder: str, safe_name: str) -> Optional[str]:
    """Build `<root>/<safe_subfolder>/<safe_name>` and verify it with the
    `local._is_path_under` realpath-then-`commonpath` guard against THAT SAME
    `root`, or `None`. The one place a per-root candidate is built, shared by
    the write path (`resolve_destination_path`) and the installed check
    (`installed_path`), so the guard cannot be skipped for any root.
    `safe_subfolder`/`safe_name` must already have passed `validate_subfolder`
    /`sanitize_filename`."""
    candidate = os.path.join(root, safe_subfolder, safe_name) if safe_subfolder else os.path.join(root, safe_name)
    if not local._is_path_under(candidate, root):
        return None
    return candidate


def installed_path(kind: object, subfolder: Any, filename: Any) -> Optional[str]:
    """The path of an ALREADY-INSTALLED copy of `(kind, subfolder, filename)`
    in ANY of the kind's configured directories, or `None`.

    Deliberately a different question from `resolve_destination_path`: where a
    download WRITES is the first configured directory only, but whether the
    file is already installed must span EVERY directory ComfyUI registers
    under the kind's `folder_paths` key. ComfyUI keeps legacy folder names
    alive under the same key (`diffusion_models` also covers `models/unet`;
    `text_encoders` also covers `models/clip`), and `local.list_models` (the
    Installed tab, via `folder_paths.get_filename_list`) already spans them
    all -- so a model sitting in `models/unet` must read as installed on its
    Civitai card too, instead of offering a redundant download that would
    write a duplicate into `models/diffusion_models`.

    Same security posture as `resolve_destination_path`: the `kind` whitelist
    short-circuits before `folder_paths` is touched, filename/subfolder are
    sanitised once up front, and every candidate goes through
    `_candidate_under_root` against the root it was built under. Fails CLOSED
    (`None`) on anything unresolvable.
    """
    folder = folder_for_kind(kind)
    if folder is None:
        return None

    safe_name = sanitize_filename(filename)
    if safe_name is None:
        return None

    safe_subfolder = validate_subfolder(subfolder)
    if safe_subfolder is None:
        return None

    for root in local._model_dirs(folder):
        candidate = _candidate_under_root(root, safe_subfolder, safe_name)
        if candidate is not None and os.path.isfile(candidate):
            return candidate
    return None


def destination_exists(kind: object, subfolder: Any, filename: Any) -> bool:
    """Whether `(kind, subfolder, filename)` is already on disk in ANY of the
    kind's configured directories -- decision 2's "already on disk => no
    download" check (see `installed_path` for why this spans roots while the
    write destination does not). `False` for anything that doesn't resolve.

    This is the guarantee a partial download must never satisfy: it only
    ever inspects the real file itself, never a `.part` sibling (see this
    module's own top docstring).
    """
    return installed_path(kind, subfolder, filename) is not None


def part_path_for(dest_path: str) -> str:
    """The in-flight scratch path a download streams to before the atomic
    rename -- always `<dest_path>.part`, so it sits next to (and is
    trivially found beside) the file it will become."""
    return dest_path + ".part"


# ---------------------------------------------------------------------------
# URL / redirect safety.
# ---------------------------------------------------------------------------


def _is_https(url: Any) -> bool:
    if not isinstance(url, str):
        return False
    try:
        return urllib.parse.urlparse(url).scheme == "https"
    except ValueError:
        return False


def is_allowed_download_url(url: Any) -> bool:
    """Whether `url` is safe to use as the INITIAL download request: HTTPS,
    and its host is one of Civitai's own two known-good hosts
    (`civitai_client.CIVITAI_HOSTS`). This is deliberately STRICTER than
    `_is_safe_redirect` below -- the client fully controls this first URL
    (it comes from a download-start request body), so this is the one place
    we CAN pin to a known-good host outright, closing off the SSRF-to-write
    vector of "tell our server to fetch and write an arbitrary URL". A
    REDIRECT Civitai's own response sends us to (typically a different CDN
    host) is a different, necessarily looser check -- see `_is_safe_redirect`
    for why the two aren't the same rule.
    """
    if not isinstance(url, str):
        return False
    try:
        parsed = urllib.parse.urlparse(url)
    except ValueError:
        return False
    hostname = (parsed.hostname or "").lower()
    return parsed.scheme == "https" and hostname in civitai_client.CIVITAI_HOSTS


def _unsafe_ip(ip: ipaddress._BaseAddress) -> bool:
    """Every address CLASS a redirect target must never resolve to -- the
    full unsafe set, checked against EVERY address a hostname resolves to,
    not just the first."""
    return (
        ip.is_private or ip.is_loopback or ip.is_link_local
        or ip.is_reserved or ip.is_multicast or ip.is_unspecified
    )


def _is_safe_redirect(
    url: str,
    *,
    resolver: Callable[[str, Optional[int]], Any] = socket.getaddrinfo,
) -> bool:
    """Whether following a REDIRECT to `url` is safe (§9 / the M2 brief:
    "do not follow a redirect to another scheme or to a non-Civitai host
    without re-validating"). Unlike `is_allowed_download_url` (which pins
    the INITIAL url to Civitai's own two hosts), a redirect's destination is
    legitimately a third-party CDN host we don't control -- Civitai itself
    redirects real downloads off-host -- so this only enforces what matters
    for safety regardless of WHICH host: still HTTPS (no scheme downgrade
    partway through a transfer), and not a private/loopback/link-local/
    reserved/multicast/unspecified address (the SSRF-shaped risk: a
    compromised or malicious redirect pointing our server at its OWN
    internal network, or at a cloud metadata endpoint -- squarely in scope
    since the owner runs on Colab).

    🔒 SECURITY FIX (2026-07-30, confirmed SSRF bypass): this used to call
    `ipaddress.ip_address(hostname)` directly on the hostname STRING and
    treat a `ValueError` as "not a bare IP literal, therefore a real
    hostname, therefore allowed". That is wrong: `ipaddress.ip_address`
    parses ONLY dotted-quad/IPv6 literal syntax, but the platform resolver
    (and hence `urllib`'s own eventual connection) accepts several OTHER
    numeric encodings as the exact same address -- decimal (`2130706433`),
    hex (`0x7f.0.0.1`), and a bare integer (`0` -> `0.0.0.0`) all measurably
    resolve to loopback/unspecified/link-local (including the cloud
    metadata address, `169.254.169.254`, as `2852039166`) on this platform's
    resolver, and every one of them fell into the `except ValueError: return
    True` branch -- allowed. Now this function RESOLVES the hostname (via
    `getaddrinfo`, the same resolution `urllib` itself performs before
    connecting) and checks EVERY returned address, which closes every
    numeric encoding AND the case where a perfectly normal-looking DNS name
    simply points at an internal address -- something a syntax check could
    never catch at all.

    Resolution failure is treated as UNSAFE (`False`), never as "couldn't
    tell, so allow" -- an unresolvable redirect target is refused outright.

    ⚠️ RESIDUAL RISK, stated honestly rather than implied away: this is
    resolve-THEN-connect, not connect-time address pinning. A DNS-rebinding
    attacker controls a name that resolves safely for THIS check and then
    answers differently (to a private/internal address) a moment later when
    `urllib` performs its OWN, separate resolution to actually connect --
    that TOCTOU window is NOT closed here. Fully closing it means pinning
    the resolved address for the real connection itself, which stdlib
    `urllib` does not make straightforward (it re-resolves internally with
    no hook to supply a pre-resolved address). Out of scope for this fix;
    recorded here so it is not mistaken for solved.

    `resolver` (keyword-only, defaults to the real `socket.getaddrinfo`) is
    the seam this function's own test suite uses to exercise "a DNS name
    that resolves to a private address" and "resolution fails" without
    depending on real, external DNS being reachable in a test environment --
    the concrete numeric-encoding bypasses above are tested against the
    REAL resolver instead, since those are local address-parsing behaviour,
    not a network call.
    """
    try:
        parsed = urllib.parse.urlparse(url)
    except ValueError:
        return False
    if parsed.scheme != "https":
        return False
    hostname = parsed.hostname
    if not hostname:
        return False
    hostname = hostname.lower()
    if hostname == "localhost":
        return False

    try:
        addr_infos = resolver(hostname, None)
    except (socket.gaierror, UnicodeError, OSError):
        return False
    if not addr_infos:
        return False

    for info in addr_infos:
        sockaddr = info[4]
        raw_ip = sockaddr[0].split("%", 1)[0]  # drop an IPv6 zone id (`fe80::1%eth0`) before parsing
        try:
            ip = ipaddress.ip_address(raw_ip)
        except ValueError:
            return False  # an address we can't even parse -- refuse, don't guess
        if _unsafe_ip(ip):
            return False
    return True


class _SafeRedirectHandler(urllib.request.HTTPRedirectHandler):
    """Refuses to follow a redirect `_is_safe_redirect` rejects. Returning
    `None` from `redirect_request` (per `urllib.request`'s own documented
    contract) means "do not redirect" -- the caller then sees the original
    3xx response rather than a followed one, which `stream_download` treats
    as a plain HTTP error (a 3xx not handled by `urlopen` surfaces as
    `urllib.error.HTTPError` there)."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):  # noqa: D102 - stdlib override
        if not _is_safe_redirect(newurl):
            return None
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def _default_download_opener(url: str, timeout: float, headers: Optional[Dict[str, str]] = None):
    """The real network call, with the safe-redirect handler installed --
    tests inject a fake `opener(url, timeout)` (same seam as
    `civitai_client._default_opener`) so every branch below is exercised
    with no real socket."""
    opener = urllib.request.build_opener(_SafeRedirectHandler())
    # `headers` carries `Range`/`If-Range` for a resumed transfer. stdlib's
    # `redirect_request` copies every non-content request header onto the
    # redirected request, so they reach the signed CDN URL too (pinned by a
    # test -- `_SafeRedirectHandler` only adds a veto, it never rebuilds).
    request_headers = {"User-Agent": civitai_client._USER_AGENT}
    if headers:
        request_headers.update(headers)
    request = urllib.request.Request(url, headers=request_headers)
    return opener.open(request, timeout=timeout)


def _content_length(response: Any) -> Optional[int]:
    try:
        headers = response.headers
        value = headers.get("Content-Length") if headers is not None else None
    except AttributeError:
        return None
    if value is None:
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _is_html_content_type(response: Any) -> bool:
    """Whether `response`'s `Content-Type` header names the `text/html`
    MEDIA TYPE -- parsed as a media type (split on the first `;`, so a
    trailing `charset=...` parameter doesn't matter), never string-matched
    against the whole header value. A missing header, or any other media
    type, is `False` -- never invent a requirement the server didn't state
    (same stance as `_content_length`'s "no header -> skip, don't fail").

    This is the confirmed-bug signal (see this module's own top docstring,
    2026-07-30 fix #2): Civitai can answer a gated download with a `200` and
    its own login page instead of a `401`/`403`, so neither `_http_error_
    result` nor the post-download integrity gates below ever see it. An HTML
    body is never a valid model file under any circumstance, so this check
    runs BEFORE any bytes are read or written.
    """
    try:
        headers = response.headers
        value = headers.get("Content-Type") if headers is not None else None
    except AttributeError:
        return False
    if not isinstance(value, str):
        return False
    media_type = value.split(";", 1)[0].strip().lower()
    return media_type == "text/html"


def _html_login_page_result() -> Dict[str, Any]:
    """The result for `_is_html_content_type` confirming a `200` response is
    actually an HTML page, not a file -- reported as the SAME `"key_required"`
    reason a confirmed 401/403 body produces (`_is_key_required_body`/
    `_http_error_result`), routed through the same existing UI affordance
    rather than a parallel one (task brief). `bytes_written` is always `0`
    here: this fires before the `.part` file even exists, so nothing was
    ever written and nothing needs cleaning up."""
    return {
        "reason": "key_required",
        "message": (
            "Civitai returned a web page instead of a file -- this usually "
            "means the download needs an API key. Add one in "
            "Settings -> AnimaFlow -> Controls."
        ),
        "bytes_written": 0,
    }


def _is_key_required_body(exc: urllib.error.HTTPError) -> bool:
    """Whether `exc`'s body is Civitai's OWN documented "you must be logged
    in to download this" shape, as opposed to a 401/403 that merely LOOKS
    like an auth failure because of the status code alone -- a WAF/edge
    rejection (e.g. the 2026-07-30 User-Agent bug -- `civitai_client.py`'s
    `_USER_AGENT` docstring has the measurement), a proxy, or anything else
    upstream of Civitai's own API code ever answering.

    Verified live (2026-07-30) against three real early-access LoRA
    versions: Civitai's genuine 401 is `Content-Type: application/json`,
    body `{"error": "Unauthorized", "message": "The creator of this asset
    requires you to be logged in to download it"}`. This checks for that
    shape specifically -- a JSON body with an `"error"`/`"message"` field
    that reads as an auth refusal -- rather than trusting the status code by
    itself. Never raises: a body that can't be read or parsed, or isn't a
    dict, is simply NOT confirmed (`False`), the safe default (§8: naming
    the WRONG thing to do is worse than not naming one).
    """
    headers = exc.headers
    content_type = headers.get("Content-Type", "") if headers is not None else ""
    if "json" not in content_type.lower():
        return False
    try:
        body = exc.read(4096)
    except Exception:  # noqa: BLE001 - an unreadable body is just "not confirmed"
        return False
    try:
        data = json.loads(body)
    except (ValueError, TypeError):
        return False
    if not isinstance(data, dict):
        return False
    error_field = str(data.get("error", "")).lower()
    message_field = str(data.get("message", "")).lower()
    return "unauthorized" in error_field or "logged in" in message_field or "api key" in message_field


# ---------------------------------------------------------------------------
# Failure messages (2026-12 "say WHY" rework). Every user-visible failure
# names the concrete cause -- HTTP status + reason phrase, the exception class
# and its (redacted) text, bytes got/expected -- and, when a partial file was
# kept for resuming, says so. NOTHING here may ever contain the API key:
# `_redact_text` strips `token=`/`api_key=`/`apikey=` from any exception text
# (some stdlib/third-party exceptions echo the request URL).
# ---------------------------------------------------------------------------

_SECRET_TEXT_RE = re.compile(r"(?i)(?:token|api_key|apikey)=[^\s&'\")]*")
# A signed CDN URL carries its credential in other parameters: drop the whole query.
_URL_QUERY_RE = re.compile(r"""(?i)(https?://[^\s'"?]+)\?[^\s'")]*""")

# HTTP statuses that mean "the server had a bad moment", not "this file is
# wrong" -- a partial `.part` is KEPT across these (a retry will likely work).
_TRANSIENT_HTTP_CODES = frozenset({408, 425, 429, 500, 502, 503, 504})


def _redact_text(text: Any) -> str:
    return _URL_QUERY_RE.sub(r"\1?[redacted]", _SECRET_TEXT_RE.sub("[redacted]", str(text)))


def _describe_exc(exc: BaseException) -> str:
    """`ClassName: text` for `exc`, redacted and length-capped (a `URLError`
    is described by its `.reason`, the part that actually names the cause)."""
    if isinstance(exc, urllib.error.URLError) and not isinstance(exc, urllib.error.HTTPError):
        reason = exc.reason
        if isinstance(reason, BaseException):
            return _describe_exc(reason)
        text = _redact_text(reason)
        name = "URLError"
    else:
        text = _redact_text(exc)
        name = type(exc).__name__
    if len(text) > 200:
        text = text[:200] + "..."
    return f"{name}: {text}" if text else name


def _fmt_bytes(n: Any) -> str:
    try:
        value = float(n)
    except (TypeError, ValueError):
        return "0 B"
    if value >= 1024 ** 3:
        return f"{value / 1024 ** 3:.1f} GB"
    if value >= 1024 ** 2:
        return f"{value / 1024 ** 2:.0f} MB"
    if value >= 1024:
        return f"{value / 1024:.0f} KB"
    return f"{int(value)} B"


def _at_phrase(written: int, total: Optional[int]) -> str:
    if total:
        return f"at {_fmt_bytes(written)} of {_fmt_bytes(total)}"
    return f"at {_fmt_bytes(written)}"


def _kept_note(kept: int) -> str:
    return f" {_fmt_bytes(kept)} kept -- Retry continues from there."


def _http_status_phrase(exc: urllib.error.HTTPError) -> str:
    reason = getattr(exc, "reason", None)
    if not isinstance(reason, str) or not reason.strip():
        reason = http.client.responses.get(exc.code, "")
    return f"{exc.code} {_redact_text(reason)}".strip()


def _http_error_result(exc: urllib.error.HTTPError) -> Dict[str, Any]:
    phrase = _http_status_phrase(exc)
    if exc.code in (401, 403):
        if _is_key_required_body(exc):
            # A distinct, machine-readable reason -- NEVER folded into a
            # generic offline/failure bucket (§8: "say so in the UI naming
            # what to do -- never a bare 401"). CONFIRMED by
            # `_is_key_required_body`, not assumed from the status code alone
            # (2026-07-30 fix -- an unrelated User-Agent rejection used to be
            # reported as this exact reason).
            return {"reason": "key_required", "message": "Civitai requires an API key for this file (early access or a restricted download).", "bytes_written": 0}
        # A 401/403 that did NOT confirm Civitai's own "you need to be
        # logged in" shape -- most likely an edge/WAF-level rejection, not
        # evidence a key would fix anything.
        return {
            "reason": "offline", "offline_reason": "forbidden",
            "message": f"Civitai refused this download ({phrase}) -- the response did not say an API key is needed.",
            "bytes_written": 0,
        }
    if exc.code == 404:
        return {"reason": "offline", "offline_reason": "notfound", "message": f"Civitai returned {phrase} for this file -- it may have been removed, or the link is stale.", "bytes_written": 0}
    if exc.code == 429:
        return {"reason": "offline", "offline_reason": "rate_limited", "message": f"Civitai returned {phrase} (rate limited) -- wait a little before retrying.", "bytes_written": 0}
    return {"reason": "offline", "offline_reason": "unknown", "message": f"Civitai returned {phrase}.", "bytes_written": 0}


def _timeout_message(timeout: Any, written: int) -> str:
    try:
        secs = f"{float(timeout):g}"
    except (TypeError, ValueError):
        secs = "?"
    where = f" at {_fmt_bytes(written)}" if written else ""
    return f"Timed out after {secs} s with no data{where}."


def _network_failure_result(exc: BaseException, *, written: int, total: Optional[int], timeout: Any) -> Dict[str, Any]:
    """The result for a network-level failure that is NOT an HTTP status:
    a timeout, a refused/reset/dropped connection, a TLS error, an unknown
    exception while reading. `written > 0` means the connection broke
    mid-transfer (worded as a drop); otherwise it never got going."""
    if isinstance(exc, (socket.timeout, TimeoutError)) or (
        isinstance(exc, urllib.error.URLError)
        and civitai_client._classify_urlerror(exc) == "timeout"
    ):
        return {"reason": "offline", "offline_reason": "timeout", "message": _timeout_message(timeout, written), "bytes_written": written}
    desc = _describe_exc(exc)
    if written:
        return {"reason": "offline", "offline_reason": "unknown", "message": f"Connection dropped {_at_phrase(written, total)} ({desc}).", "bytes_written": written}
    if isinstance(exc, urllib.error.URLError):
        reason = civitai_client._classify_urlerror(exc)
        return {"reason": "offline", "offline_reason": reason, "message": f"Couldn't reach Civitai ({desc}).", "bytes_written": written}
    return {"reason": "offline", "offline_reason": "unknown", "message": f"Download failed ({desc}).", "bytes_written": written}


def _url_error_result(exc: urllib.error.URLError) -> Dict[str, Any]:
    return _network_failure_result(exc, written=0, total=None, timeout=30.0)


# ---------------------------------------------------------------------------
# `.part` + resume sidecar (docs/lora-loader-design.md §9c).
# ---------------------------------------------------------------------------


def part_meta_path_for(dest_path: str) -> str:
    """`<dest_path>.part.json` -- the resume sidecar that sits beside the
    `.part` and says WHICH file those bytes belong to."""
    return part_path_for(dest_path) + ".json"


def _source_id(url: str) -> str:
    """What identifies the remote file WITHOUT the credential: the URL with
    its `token`/`api_key` query parameters stripped (`logs.redact_url`).
    This is the ONLY form of the URL that may ever be written to disk."""
    return logs_mod.redact_url(url)


def _file_size(path: str) -> int:
    try:
        return os.path.getsize(path) if os.path.isfile(path) else 0
    except OSError:
        return 0


def _read_part_meta(part_path: str) -> Optional[Dict[str, Any]]:
    try:
        with open(part_path + ".json", "r", encoding="utf-8") as fh:
            data = json.load(fh)
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def _write_part_meta(part_path: str, meta: Dict[str, Any]) -> bool:
    """Atomic and best-effort: a sidecar that can't be written just means this
    `.part` won't be resumable -- never a failure. Returns whether it landed."""
    tmp = part_path + ".json.tmp"
    try:
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump(meta, fh)
        os.replace(tmp, part_path + ".json")
        return True
    except (OSError, TypeError, ValueError):
        with contextlib.suppress(OSError):
            os.remove(tmp)
        return False


def _meta_source(meta: Optional[Dict[str, Any]]) -> Optional[str]:
    """A multi-part sidecar names its source `seg_source`, NOT `source`: a
    version of this pack that predates pieces then discards the sparse `.part`
    instead of mistaking its size for progress."""
    if not meta:
        return None
    return meta.get("seg_source") if "ranges" in meta else meta.get("source")


def _meta_ranges(meta: Dict[str, Any], size: int) -> List[List[int]]:
    """The completed `[start, end)` ranges a multi-part sidecar claims, clipped
    to what the file can actually hold. `[]` for anything malformed."""
    try:
        return segmented.merge_ranges([(max(0, int(s)), min(int(e), size)) for s, e in meta["ranges"]])
    except (KeyError, TypeError, ValueError):
        return []


def _kept_bytes(part_path: str) -> int:
    """Bytes of `part_path` worth resuming from. For a multi-part file that is
    the sum of its completed ranges -- the file's size says nothing."""
    size = _file_size(part_path)
    meta = _read_part_meta(part_path) if size > 0 else None
    if meta is not None and "ranges" in meta:
        return sum(end - start for start, end in _meta_ranges(meta, size))
    return size


def _cleanup_part(part_path: str) -> None:
    """Best-effort removal of an in-flight `.part` file AND its resume
    sidecar. Never raises: a permissions error deleting it is unfortunate,
    but must not become a SECOND failure on top of the download's own."""
    for path in (part_path, part_path + ".json", part_path + ".json.tmp"):
        try:
            if os.path.isfile(path) or os.path.islink(path):
                os.remove(path)
        except OSError:
            pass


def _header(response: Any, name: str) -> Optional[str]:
    try:
        headers = response.headers
        value = headers.get(name) if headers is not None else None
    except AttributeError:
        return None
    return value if isinstance(value, str) and value else None


def _response_status(response: Any) -> int:
    status = getattr(response, "status", None)
    if isinstance(status, int):
        return status
    getcode = getattr(response, "getcode", None)
    if callable(getcode):
        try:
            code = getcode()
            if isinstance(code, int):
                return code
        except Exception:  # noqa: BLE001
            pass
    return 200


_CONTENT_RANGE_RE = re.compile(r"^\s*bytes\s+(\d+)\s*-\s*(\d+)\s*/\s*(\d+|\*)\s*$", re.IGNORECASE)


def _parse_content_range(value: Optional[str]) -> Optional[tuple]:
    """`(start, end, total_or_None)` from `bytes S-E/T`, else `None`."""
    if not value:
        return None
    match = _CONTENT_RANGE_RE.match(value)
    if not match:
        return None
    total = None if match.group(3) == "*" else int(match.group(3))
    return int(match.group(1)), int(match.group(2)), total


def _open(opener: Callable[..., Any], url: str, timeout: float, headers: Optional[Dict[str, str]]):
    # Extra request headers are passed ONLY when there are some, so an
    # opener that predates resume (`(url, timeout)`) keeps working.
    if headers:
        return opener(url, timeout, headers=headers)
    return opener(url, timeout)


# ---------------------------------------------------------------------------
# Where the time goes (measurement only -- nothing here changes a transfer).
# ---------------------------------------------------------------------------


def _new_timing() -> Dict[str, Any]:
    """One `stream_download` call's accumulators, shared by both `_transfer`
    attempts when it restarts from zero. `bytes` counts what was read off the
    network by THIS call, never a resumed `.part`'s bytes already on disk."""
    return {
        "entered": False, "read_s": 0.0, "write_s": 0.0, "finalize_s": 0.0, "loop_s": 0.0, "bytes": 0,
        "verify_s": None, "save_s": None, "connections": None, "parallel": False,
    }


@contextlib.contextmanager
def _timed(timing: Dict[str, Any], key: str, clock: Callable[[], float]):
    """Adds the body's duration to `timing[key]`, also when it raises."""
    started = clock()
    try:
        yield
    finally:
        timing[key] += clock() - started


@contextlib.contextmanager
def _timed_part_file(fh: Any, timing: Dict[str, Any], clock: Callable[[], float]):
    """`with fh:`, with the close counted as write time -- on a FUSE mount the
    flush-on-close can be where the writing actually happens."""
    try:
        yield fh
    finally:
        with _timed(timing, "write_s", clock):
            fh.close()


def _timing_fields(timing: Dict[str, Any]) -> Dict[str, Any]:
    """The additive result keys, each absent when its phase never happened.
    `download_s`/`verify_s`/`save_s` are wall time; `avg_bps` is bytes read
    over `download_s`. `read_s`/`write_s` are omitted once pieces ran in
    parallel -- sums across threads would mislead."""
    fields: Dict[str, Any] = {}
    if timing["entered"]:
        avg = int(round(timing["bytes"] / timing["loop_s"])) if timing["bytes"] and timing["loop_s"] > 0 else None
        fields.update({
            "download_s": round(timing["loop_s"], 3),
            "finalize_s": round(timing["finalize_s"], 3),
            "transferred_bytes": timing["bytes"],
            "avg_bps": avg,
            "connections": timing["connections"] or 1,
        })
        if not timing["parallel"]:
            fields.update({"read_s": round(timing["read_s"], 3), "write_s": round(timing["write_s"], 3)})
    for key in ("verify_s", "save_s"):
        if timing[key] is not None:
            fields[key] = round(timing[key], 3)
    return fields


# ---------------------------------------------------------------------------
# The stream itself.
# ---------------------------------------------------------------------------


def stream_download(
    url: str,
    dest_path: str,
    *,
    max_size_bytes: int = DEFAULT_MAX_DOWNLOAD_BYTES,
    timeout: float = 30.0,
    chunk_size: int = _CHUNK_SIZE,
    opener: Optional[Callable[..., Any]] = None,
    progress_cb: Optional[Callable[[int, Optional[int]], None]] = None,
    should_cancel: Optional[Callable[[], bool]] = None,
    expected_sha256: Optional[str] = None,
    clock: Callable[[], float] = time.monotonic,
    phase_cb: Optional[Callable[[str, int, Optional[int]], None]] = None,
    max_connections: int = 1,
    staging: Optional[staging_mod.StagingPolicy] = None,
    piece_size: int = segmented.PIECE_SIZE,
    parallel_min_size: int = segmented.MIN_PARALLEL_SIZE,
    retry_wait: Callable[..., None] = segmented._default_retry_wait,
) -> Dict[str, Any]:
    """Console-logging wrapper (task: "wire the model browser into the
    pack's existing console-logging setting") over `_stream_download_core`
    below, which is this function's ENTIRE previous body, unchanged --
    logging is purely additive at the call boundary, never inside the
    actual transfer logic, so every existing branch/return in the core
    keeps behaving byte-for-byte as before this task.

    - `debug` -- one line BEFORE the transfer starts, naming the resolved
      request URL (`logs.format_request_debug`, always redacted -- `url`
      here can carry a Civitai `?token=...` API key, appended by `api.py`'s
      `download_start_impl` right before this is ever called); one more
      line AFTER, for any outcome OTHER than `"ok"`, naming the reason/
      message/bytes written -- this is where `"incomplete"`/`"corrupt"`/
      `"key_required"`/`"too_large"` (the task's own named failure
      branches) become distinguishable in the log.
    - `summary` -- exactly ONE line per download, ALWAYS, regardless of
      outcome: the file name, final status, bytes written, and duration.

    `logs.log_summary`/`logs.log_debug` are themselves the fail-safe
    guard (never raise, and do zero work at `"off"`) -- see their own
    docstrings; this wrapper adds no `try/except` of its own on top,
    same trust `civitai_client.fetch_json_with_host_fallback`'s own
    logging calls already place in them.
    """
    file_name = os.path.basename(dest_path) if isinstance(dest_path, str) else None
    logs_mod.log_debug(_logger, logs_mod.format_request_debug, url=url)
    started = clock()
    result = _stream_download_core(
        url, dest_path,
        max_size_bytes=max_size_bytes, timeout=timeout, chunk_size=chunk_size,
        opener=opener, progress_cb=progress_cb, should_cancel=should_cancel,
        expected_sha256=expected_sha256, clock=clock, phase_cb=phase_cb,
        max_connections=max_connections, staging=staging, piece_size=piece_size,
        parallel_min_size=parallel_min_size, retry_wait=retry_wait,
    )
    duration_ms = (clock() - started) * 1000
    reason = result.get("reason") if isinstance(result, dict) else None
    bytes_written = result.get("bytes_written", 0) if isinstance(result, dict) else 0
    logs_mod.log_summary(
        _logger, logs_mod.format_download_summary,
        file_name=file_name, reason=reason, bytes_written=bytes_written, duration_ms=duration_ms,
        **{key: result.get(key) for key in ("read_s", "write_s", "finalize_s", "avg_bps", "download_s", "verify_s", "save_s", "connections") if isinstance(result, dict)},
    )
    if reason != "ok":
        logs_mod.log_debug(
            _logger, logs_mod.format_download_failure_debug,
            reason=reason, message=(result.get("message", "") if isinstance(result, dict) else ""),
            bytes_written=bytes_written,
        )
    return result


def _stream_download_core(
    url: str,
    dest_path: str,
    *,
    max_size_bytes: int = DEFAULT_MAX_DOWNLOAD_BYTES,
    timeout: float = 30.0,
    chunk_size: int = _CHUNK_SIZE,
    opener: Optional[Callable[..., Any]] = None,
    progress_cb: Optional[Callable[[int, Optional[int]], None]] = None,
    should_cancel: Optional[Callable[[], bool]] = None,
    expected_sha256: Optional[str] = None,
    clock: Callable[[], float] = time.monotonic,
    phase_cb: Optional[Callable[[str, int, Optional[int]], None]] = None,
    max_connections: int = 1,
    staging: Optional[staging_mod.StagingPolicy] = None,
    piece_size: int = segmented.PIECE_SIZE,
    parallel_min_size: int = segmented.MIN_PARALLEL_SIZE,
    retry_wait: Callable[..., None] = segmented._default_retry_wait,
) -> Dict[str, Any]:
    """Download `url` into a partial file, then atomically put it at
    `dest_path` on success (§9) -- ALWAYS returns a dict, never raises for a
    network/write-level failure, matching `civitai_client`'s own "always
    answer, never raise" contract.

    `{"reason": ..., "message": str, "bytes_written": int}` where `reason`
    is one of:
      - `"ok"`             -- the atomic rename happened; `dest_path` is now
        the complete file, and no partial file is left.
      - `"cancelled"`      -- `should_cancel()` returned `True` while
        downloading, verifying or saving (an explicit discard); every partial
        file is cleaned up.
      - `"too_large"`      -- over `max_size_bytes`; cleaned up.
      - `"key_required"`   -- 401/403 with Civitai's confirmed "you must be
        logged in" body, or a `200` whose `Content-Type` is `text/html`
        (2026-07-30 fix #2). Cleaned up.
      - `"offline"`        -- a network-level failure, with `offline_reason`
        (`timeout`/`dns_tls`/`unreadable`/`rate_limited`/`notfound`/
        `forbidden`/`unknown`) plus `"invalid_url"` for a non-HTTPS `url`.
        RESUMABLE (partial kept) when it is a timeout/connection failure/
        transient HTTP status (408/425/429/5xx) and bytes are on disk.
      - `"write_error"`    -- couldn't create the folder, write, or rename.
        Cleaned up, EXCEPT a failed copy from staging, which keeps the
        finished staged file so a retry only copies.
      - `"incomplete"`     -- the stream stopped before the expected total
        arrived. RESUMABLE.
      - `"corrupt"`        -- not a valid safetensors header, or (resumed or
        multi-part) the SHA256 doesn't match. Cleaned up.

    PARALLEL (`max_connections > 1`). The first request is `Range: bytes=0-`.
    A genuine `206` with a known total of at least `parallel_min_size` is
    split into pieces fetched by several connections (`segmented.py`);
    anything else (`200`, unknown total, small file) is streamed from that
    same response. Every piece must be a `206` with the exact range, the same
    total and the same strong ETag, else everything is discarded and fetched
    once more as a single stream.

    RESUME (docs/lora-loader-design.md §9c). A resumable failure keeps the
    partial plus a `.json` sidecar (`etag`, `last_modified`, `total`, and the
    URL WITHOUT its token). A single-stream partial is contiguous, so its size
    is the progress. A multi-part one is sparse: its sidecar lists the
    completed `ranges` and only the gaps are fetched. The next call sends
    `Range` (+ `If-Range`) from the first missing byte; a `200` truncates and
    restarts on the same response; a `416` or a wrong range discards and
    makes ONE fresh request.

    STAGING (`staging` set, destination on a network/FUSE mount). The partial
    lives on local disk, passes every gate there, and is copied to
    `<dest>.part` then renamed -- see `staging.py` for the decision, and for
    the tradeoff: a staged partial is lost if the runtime dies. A resumable
    `<dest>.part` from before is finished where it is.

    Local space: the rest of the download, plus the whole file again when the
    destination is a network/FUSE mount (its client caches the copy locally),
    plus the headroom. If that doesn't fit, a fresh download goes beside the
    destination; a staged partial is still continued while its remaining bytes
    fit, and a finished staged file is always copied.

    `dest_path` itself is only ever created by the atomic rename of a
    complete, gate-passing file, so `destination_exists` never counts a
    partial download as installed.

    TIMING. See `_timing_fields`.
    """
    if not _is_https(url):
        return {"reason": "offline", "offline_reason": "invalid_url", "message": "Refusing a non-HTTPS download URL.", "bytes_written": 0}

    opener = opener or _default_download_opener

    dest_dir = os.path.dirname(dest_path)
    if dest_dir:
        try:
            os.makedirs(dest_dir, exist_ok=True)
        except OSError as exc:
            return {"reason": "write_error", "message": f"Could not create the destination folder ({_describe_exc(exc)}).", "bytes_written": 0}

    timing = _new_timing()
    kwargs = dict(
        max_size_bytes=max_size_bytes, timeout=timeout, chunk_size=chunk_size, opener=opener,
        progress_cb=progress_cb, should_cancel=should_cancel, expected_sha256=expected_sha256,
        clock=clock, timing=timing, phase_cb=phase_cb, staging=staging, piece_size=piece_size,
        parallel_min_size=parallel_min_size, retry_wait=retry_wait,
    )
    slot = max_connections > 1
    if slot and not segmented.BUDGET.acquire(should_cancel):
        return {"reason": "cancelled", "message": "Download cancelled.", "bytes_written": 0}
    try:
        result = _transfer(url, dest_path, allow_resume=True, max_connections=max_connections, **kwargs)
        if result.get("_restart"):
            # The attempt to continue (or to stitch pieces) proved unusable and
            # has already cleaned up: ONE fresh request from zero.
            # `allow_resume=False` can never ask for another.
            single = bool(result.get("_single"))
            result = _transfer(
                url, dest_path, allow_resume=False, verify_sha=single,
                max_connections=1 if single else max_connections, **kwargs,
            )
            result["restarted"] = True
    finally:
        if slot:
            segmented.BUDGET.release()
    result.pop("_restart", None)
    result.pop("_single", None)
    result.update(_timing_fields(timing))
    return result


_CANCELLED = "Download cancelled."
# A filesystem that cannot write at an offset (some FUSE mounts).
_NO_OFFSET_WRITE_ERRNOS = frozenset({errno.EINVAL, errno.ENOSYS, errno.ENOTSUP, errno.EOPNOTSUPP, errno.ESPIPE})


def _strong_etag(value: Any) -> Optional[str]:
    return value if isinstance(value, str) and value and not value.startswith("W/") else None


def _piece_opener(
    url: str, first_response: Any, *, opener: Callable[..., Any], timeout: float, total: int, etag: Optional[str],
) -> Callable[[int, int], Any]:
    """`open_piece(start, end)` for `segmented.run`. Reuses the signed CDN URL
    the first request resolved to (memory only -- never logged, stored or
    returned); when that stops working it goes back to `url`, whose redirect
    signs a fresh one. Every request goes through `opener`, so redirects keep
    `_SafeRedirectHandler`."""
    lock = threading.Lock()

    def resolved_url(response: Any) -> Optional[str]:
        geturl = getattr(response, "geturl", None)
        final = geturl() if callable(geturl) else None
        if isinstance(final, str) and final != url and _is_https(final) and _is_safe_redirect(final):
            return final
        return None

    state = {"signed": resolved_url(first_response)}

    def open_once(target: str, start: int, end: int) -> Any:
        try:
            response = opener(target, timeout, headers={"Range": f"bytes={start}-{end - 1}"})
        except urllib.error.HTTPError as exc:
            code = exc.code
            exc.close()
            if code == 416:
                raise segmented.PieceError("mismatch", "HTTP 416", code)
            raise segmented.PieceError("refused", f"HTTP {code}", code)
        problem = None
        if _is_html_content_type(response):
            problem = segmented.PieceError("refused", "a web page instead of the file")
        else:
            now = _strong_etag(_header(response, "ETag"))
            if (
                _response_status(response) != 206
                or _parse_content_range(_header(response, "Content-Range")) != (start, end - 1, total)
                or (etag and now and now != etag)
            ):
                problem = segmented.PieceError("mismatch", "the server sent a different file or range")
        if problem is not None:
            segmented._close(response)
            raise problem
        return response

    def open_piece(start: int, end: int) -> Any:
        with lock:
            signed = state["signed"]
        if signed is not None:
            try:
                return open_once(signed, start, end)
            except segmented.PieceError as exc:
                if exc.code not in (401, 403) and exc.label != "a web page instead of the file":
                    raise
                with lock:  # expired -- resolve again from the original URL
                    if state["signed"] == signed:
                        state["signed"] = None
        response = open_once(url, start, end)
        with lock:
            state["signed"] = resolved_url(response)
        return response

    return open_piece


def _transfer(
    url: str,
    dest_path: str,
    *,
    allow_resume: bool,
    max_connections: int,
    max_size_bytes: int,
    timeout: float,
    chunk_size: int,
    opener: Callable[..., Any],
    progress_cb: Optional[Callable[[int, Optional[int]], None]],
    should_cancel: Optional[Callable[[], bool]],
    expected_sha256: Optional[str],
    clock: Callable[[], float],
    timing: Dict[str, Any],
    phase_cb: Optional[Callable[[str, int, Optional[int]], None]],
    staging: Optional[staging_mod.StagingPolicy],
    piece_size: int,
    parallel_min_size: int,
    retry_wait: Callable[..., None],
    verify_sha: bool = False,
) -> Dict[str, Any]:
    """ONE attempt: pick where the partial lives, fill it, gate it, install
    it. Returns the final result dict, or `{"_restart": True}` (partial already
    deleted) meaning "start over from zero" (`_single`: without pieces)."""
    source = _source_id(url)
    dest_part = part_path_for(dest_path)
    part_path = dest_part

    # -- where does the partial live? --------------------------------------
    staged = staging.staged_path(dest_path, source) if staging is not None else None
    if staged is not None:
        finish_beside = allow_resume and _meta_source(_read_part_meta(dest_part)) == source and _kept_bytes(dest_part) > 0
        if not finish_beside and staging.prepare(os.path.dirname(staged)):
            part_path = staged
    is_staged = part_path != dest_part
    copy_cached = is_staged and staging.copy_is_cached(dest_path)

    def fall_back() -> None:
        """Not enough local disk: nothing has been written yet."""
        nonlocal part_path, is_staged
        staging.release(part_path)
        _cleanup_part(part_path)
        part_path, is_staged = dest_part, False
        _cleanup_part(part_path)

    def run_attempt() -> Dict[str, Any]:
        # -- decide whether we are continuing a previous partial file ------
        resume_from = 0
        prior: Dict[str, Any] = {}
        done: List[List[int]] = []  # completed ranges of a multi-part partial
        multi_prior = False
        if allow_resume:
            size = _file_size(part_path)
            meta = _read_part_meta(part_path) if size > 0 else None
            if meta is not None and _meta_source(meta) == source:
                prior = meta
                if is_staged:  # in use from here on: no stale cleanup may take it
                    staging.reserve(part_path, 0, force=True)
                if "ranges" in meta:
                    multi_prior = True
                    done = _meta_ranges(meta, size)
                    if not done:
                        _cleanup_part(part_path)
                        prior, multi_prior = {}, False
                    elif done[0][0] == 0:
                        resume_from = done[0][1]
                else:
                    resume_from = size
            else:
                _cleanup_part(part_path)  # stale / unknown provenance -- never stitch
        else:
            _cleanup_part(part_path)

        total: Optional[int] = None
        bytes_written = sum(end - start for start, end in done) if multi_prior else resume_from

        # Every byte already here (a failed copy from staging, or a run killed
        # while verifying): no network at all.
        if multi_prior:
            total = prior.get("total") if isinstance(prior.get("total"), int) else None
            if total is not None and done == [[0, total]]:
                if is_staged:  # a finished file is copied however short space is
                    staging.reserve(part_path, 0, total if copy_cached else 0, force=True)
                return finish(total, total, resumed=True, multipart=False, verified=prior.get("verified_sha256"))

        headers: Optional[Dict[str, str]] = None
        if resume_from or multi_prior:
            headers = {"Range": f"bytes={resume_from}-"}
            etag = _strong_etag(prior.get("etag"))
            validator = etag or prior.get("last_modified")
            if isinstance(validator, str) and validator:
                headers["If-Range"] = validator
        elif max_connections > 1:
            headers = {"Range": "bytes=0-"}  # the probe IS the download request

        loop_started: Optional[float] = None
        resumed = False
        in_write = False
        outcome: Optional[str] = None  # "cancelled" | "too_large"

        def _fail(result: Dict[str, Any], *, keep: bool) -> Dict[str, Any]:
            """Finish a failure: keep the partial (and say so) when `keep` and
            bytes are on disk, else delete it."""
            kept = _kept_bytes(part_path) if keep else 0
            if kept > 0:
                return {**result, "message": result.get("message", "") + _kept_note(kept), "kept_bytes": kept}
            _cleanup_part(part_path)
            return result

        def too_large_result(count: int) -> Dict[str, Any]:
            _cleanup_part(part_path)
            return {
                "reason": "too_large",
                "message": f"This file exceeds the {max_size_bytes}-byte cap (stopped after {_fmt_bytes(count)}).",
                "bytes_written": count,
            }

        def report(count: int, expected: Optional[int]) -> None:
            if is_staged and expected:
                staging.update(part_path, expected - count)
            if progress_cb is not None:
                progress_cb(count, expected)

        try:
            with _open(opener, url, timeout, headers) as response:
                # 🔒 2026-07-30 fix #2 -- checked BEFORE anything else: an HTML
                # body is never a model file (see `_is_html_content_type`).
                if _is_html_content_type(response):
                    _cleanup_part(part_path)
                    return _html_login_page_result()

                status = _response_status(response)
                parsed = _parse_content_range(_header(response, "Content-Range")) if status == 206 else None
                new_etag = _header(response, "ETag")
                mode = "wb"
                if resume_from or multi_prior:
                    if status == 206:
                        prior_etag = prior.get("etag")
                        changed = bool(new_etag and isinstance(prior_etag, str) and prior_etag and new_etag != prior_etag)
                        if multi_prior and parsed is not None and parsed[2] != prior.get("total"):
                            changed = True
                        if parsed is None or parsed[0] != resume_from or changed:
                            _cleanup_part(part_path)
                            return {"_restart": True}
                        total = parsed[2]
                        if total is None:
                            length = _content_length(response)
                            total = resume_from + length if length is not None else None
                        mode = "ab"
                        resumed = True
                    else:
                        # 200 (or anything else that reached here): the server
                        # ignored Range / If-Range said the file changed. Start
                        # over on THIS response -- no extra request.
                        bytes_written = 0
                        resume_from = 0
                        multi_prior, done = False, []
                        total = _content_length(response)
                elif status == 206 and headers is not None:
                    if parsed is None or parsed[0] != 0:
                        _cleanup_part(part_path)
                        return {"_restart": True, "_single": True}
                    total = parsed[2] if parsed[2] is not None else _content_length(response)
                else:
                    total = _content_length(response)

                if total is not None and total > max_size_bytes and headers is not None and status == 206:
                    return too_large_result(bytes_written)
                if is_staged:
                    remaining = (total or 0) - bytes_written
                    copy = (total or 0) if copy_cached else 0
                    fits = staging.reserve(part_path, remaining, copy)
                    if not fits and resumed:
                        # Don't throw a partial away over the copy allowance: a
                        # failed copy keeps the finished file for a retry.
                        fits = staging.reserve(part_path, remaining, copy, require_copy=False)
                    if not fits:
                        fall_back()  # not enough local disk for what is left
                        if resumed:
                            return {"_restart": True}
                if is_staged:
                    staging_mod.cleanup_stale(os.path.dirname(part_path), keep=part_path)

                etag_now = new_etag or (prior.get("etag") if resumed else None)
                last_modified_now = _header(response, "Last-Modified") or (prior.get("last_modified") if resumed else None)

                # -- pieces? -----------------------------------------------
                complete_206 = bool(parsed and parsed[2] is not None and parsed[1] == parsed[2] - 1)
                pieces = multi_prior or (max_connections > 1 and complete_206 and total >= parallel_min_size)
                if pieces:
                    initial = done if multi_prior else ([[0, resume_from]] if resume_from else [])
                    meta = {
                        "etag": etag_now, "last_modified": last_modified_now, "total": total, "seg_source": source,
                    }

                    def save_ranges(ranges: List[List[int]]) -> None:
                        _write_part_meta(part_path, {**meta, "ranges": ranges})

                    in_write = True
                    open(part_path, "ab").close()
                    if not _write_part_meta(part_path, {**meta, "ranges": initial}):
                        # Never leave a contiguous-style sidecar beside a file
                        # about to become sparse.
                        with contextlib.suppress(FileNotFoundError):
                            os.remove(part_path + ".json")
                    in_write = False
                    if resumed:
                        report(bytes_written, total)
                    timing["entered"] = True
                    timing["parallel"] = True
                    loop_started = clock()
                    outcome_ = segmented.run(
                        part_path, total, initial,
                        open_piece=_piece_opener(
                            url, response, opener=opener, timeout=timeout, total=total, etag=_strong_etag(etag_now),
                        ),
                        first_response=response, max_connections=max_connections, save_ranges=save_ranges,
                        piece_size=piece_size, chunk_size=chunk_size,
                        progress=lambda count: report(count, total), should_cancel=should_cancel,
                        clock=clock, retry_wait=retry_wait,
                    )
                    timing["bytes"] += outcome_["received"]
                    timing["connections"] = outcome_["connections"]
                    timing["loop_s"] += clock() - loop_started
                    loop_started = None
                    bytes_written = outcome_["written"]
                    kind, error = outcome_["status"], outcome_["error"]
                    if kind == "cancelled":
                        _cleanup_part(part_path)
                        return {"reason": "cancelled", "message": _CANCELLED, "bytes_written": bytes_written}
                    if kind == "mismatch":
                        _cleanup_part(part_path)
                        return {"_restart": True, "_single": True}
                    if kind == "write_error":
                        _cleanup_part(part_path)
                        if getattr(error, "errno", None) in _NO_OFFSET_WRITE_ERRNOS:
                            return {"_restart": True, "_single": True}
                        return {"reason": "write_error", "message": f"Could not write the file ({_describe_exc(error)}).", "bytes_written": bytes_written}
                    if kind == "failed":
                        code = error.code
                        return _fail({
                            "reason": "offline",
                            "offline_reason": "rate_limited" if code == 429 else "unknown",
                            "message": f"Connection dropped {_at_phrase(bytes_written, total)} ({error.label}).",
                            "bytes_written": bytes_written,
                        }, keep=code != 404)
                    if _file_size(part_path) > total:
                        os.truncate(part_path, total)
                    segmented._close(response)  # don't hold it through verify/save
                    return finish(bytes_written, total, resumed=resumed, multipart=True)

                in_write = True
                with _timed_part_file(open(part_path, mode), timing, clock) as out:
                    _write_part_meta(part_path, {
                        "etag": etag_now, "last_modified": last_modified_now, "total": total, "source": source,
                    })
                    in_write = False
                    if resumed:
                        report(bytes_written, total)
                    timing["entered"] = True
                    timing["connections"] = 1
                    loop_started = clock()
                    while True:
                        if should_cancel is not None and should_cancel():
                            outcome = "cancelled"
                            break
                        with _timed(timing, "read_s", clock):
                            chunk = response.read(chunk_size)
                        if not chunk:
                            break
                        timing["bytes"] += len(chunk)
                        bytes_written += len(chunk)
                        if bytes_written > max_size_bytes:
                            outcome = "too_large"
                            break
                        in_write = True
                        with _timed(timing, "write_s", clock):
                            out.write(chunk)
                        in_write = False
                        report(bytes_written, total)
        except urllib.error.HTTPError as exc:
            if exc.code == 416 and headers is not None:
                _cleanup_part(part_path)
                # A fresh probe refused: ask again without any Range.
                return {"_restart": True, "_single": not (resume_from or multi_prior)}
            result = {**_http_error_result(exc), "bytes_written": bytes_written}
            return _fail(result, keep=exc.code in _TRANSIENT_HTTP_CODES)
        except Exception as exc:  # noqa: BLE001 - degrade to a described failure, never raise
            if isinstance(exc, OSError) and in_write and not isinstance(exc, urllib.error.URLError):
                _cleanup_part(part_path)
                return {"reason": "write_error", "message": f"Could not write the file ({_describe_exc(exc)}).", "bytes_written": bytes_written}
            result = _network_failure_result(exc, written=bytes_written, total=total, timeout=timeout)
            return _fail(result, keep=True)
        finally:
            # After the `with`, so the part file's close is inside the total.
            if loop_started is not None:
                timing["loop_s"] += clock() - loop_started

        if outcome == "cancelled":
            _cleanup_part(part_path)
            return {"reason": "cancelled", "message": _CANCELLED, "bytes_written": bytes_written}
        if outcome == "too_large":
            return too_large_result(bytes_written)

        # Gate 1 -- length. Short of the expected total = the connection ended
        # early: RESUMABLE, keep the bytes. `total is None` (no length header)
        # means the check can't run -- skipped, not failed.
        if total is not None and bytes_written < total:
            return _fail({
                "reason": "incomplete",
                "message": f"The download ended early {_at_phrase(bytes_written, total)} -- the server closed the connection before sending the whole file.",
                "bytes_written": bytes_written,
            }, keep=True)
        return finish(bytes_written, total, resumed=resumed, multipart=False)

    def finish(
        bytes_written: int, total: Optional[int], *, resumed: bool, multipart: bool, verified: Any = None,
    ) -> Dict[str, Any]:
        """The integrity gates, ALL before anything reaches `dest_path`, then
        the install (a rename, or a copy from staging)."""

        def gate_failed(result: Dict[str, Any]) -> Dict[str, Any]:
            _cleanup_part(part_path)
            # A stitched file that fails may just be stitched from the wrong
            # bytes -- start over once. A fresh one reports as before.
            if multipart:
                return {"_restart": True, "_single": True}
            return {"_restart": True} if resumed and allow_resume else result

        if total is not None and (bytes_written > total or (multipart and _file_size(part_path) != total)):
            return gate_failed({
                "reason": "incomplete",
                "message": f"The download is longer than expected: got {_fmt_bytes(bytes_written)}, the server announced {_fmt_bytes(total)}. The file was not saved.",
                "bytes_written": bytes_written,
            })

        # Gate 2 -- safetensors header sanity (an HTML error page served with a
        # correct `Content-Length` for itself).
        if dest_path.lower().endswith(_SAFETENSORS_DEST_SUFFIXES):
            if not local.is_valid_safetensors_header(part_path):
                return gate_failed({
                    "reason": "corrupt",
                    "message": (
                        f"The {_fmt_bytes(bytes_written)} received are not a valid safetensors file "
                        "(the header could not be read) -- Civitai may have served an error page. The file was not saved."
                    ),
                    "bytes_written": bytes_written,
                })

        # Gate 3 -- SHA256, only for a stitched file (hashing multiple GB is
        # not free, and a fresh single stream has no splice to verify).
        expected = expected_sha256.strip().lower() if isinstance(expected_sha256, str) else ""
        already = bool(expected) and verified == expected
        if expected and (resumed or multipart or verify_sha) and not already:
            if phase_cb is not None:
                phase_cb("verifying", 0, None)

            def check_cancel() -> None:
                if should_cancel is not None and should_cancel():
                    raise staging_mod.CopyCancelled()

            started = clock()
            try:
                actual = hashing.sha256_file(part_path, on_chunk=check_cancel)
            except staging_mod.CopyCancelled:
                _cleanup_part(part_path)
                return {"reason": "cancelled", "message": _CANCELLED, "bytes_written": bytes_written}
            except OSError:
                actual = None
            finally:
                timing["verify_s"] = (timing["verify_s"] or 0.0) + clock() - started
            if actual is not None and actual.lower() != expected:
                return gate_failed({
                    "reason": "corrupt",
                    "message": "The downloaded file's SHA256 does not match Civitai's. The file was not saved.",
                    "bytes_written": bytes_written,
                })
            already = actual is not None

        if is_staged:
            return install_staged(bytes_written, expected if already else None)
        try:
            with _timed(timing, "finalize_s", clock):
                os.replace(part_path, dest_path)
        except OSError as exc:
            _cleanup_part(part_path)
            return {"reason": "write_error", "message": f"Could not finalise the download ({_describe_exc(exc)}).", "bytes_written": bytes_written}
        with contextlib.suppress(OSError):
            os.remove(part_path + ".json")
        return {"reason": "ok", "message": "", "bytes_written": bytes_written}

    def install_staged(bytes_written: int, verified: Optional[str]) -> Dict[str, Any]:
        size = _file_size(part_path)
        # Marks the staged file finished, so a retry only copies.
        _write_part_meta(part_path, {
            "seg_source": source, "total": size, "ranges": [[0, size]], "verified_sha256": verified,
        })
        if phase_cb is not None:
            phase_cb("saving", 0, size)
        started = clock()
        # A sidecar left from another run must never describe this copy.
        with contextlib.suppress(OSError):
            os.remove(dest_part + ".json")

        def kept_failure(why: str) -> Dict[str, Any]:
            _cleanup_part(dest_part)
            return {
                "reason": "write_error",
                "message": f"Downloaded, but {why}. The finished file is kept on local disk -- Retry only copies it.",
                "bytes_written": bytes_written, "kept_bytes": size,
            }

        try:
            copied = staging_mod.copy_file(
                part_path, dest_part, should_cancel=should_cancel,
                on_progress=None if phase_cb is None else lambda count: phase_cb("saving", count, size),
            )
            if copied != size or os.path.getsize(dest_part) != size:
                return kept_failure("the copy to the destination came out the wrong size")
            if should_cancel is not None and should_cancel():
                raise staging_mod.CopyCancelled()
            if os.path.exists(dest_path):
                return kept_failure("a file with this name appeared at the destination and was not overwritten")
            with _timed(timing, "finalize_s", clock):
                os.replace(dest_part, dest_path)
        except staging_mod.CopyCancelled:
            _cleanup_part(dest_part)
            _cleanup_part(part_path)
            return {"reason": "cancelled", "message": _CANCELLED, "bytes_written": bytes_written}
        except OSError as exc:
            return kept_failure(f"couldn't copy it to the destination ({_describe_exc(exc)})")
        finally:
            timing["save_s"] = (timing["save_s"] or 0.0) + clock() - started
        _cleanup_part(part_path)
        return {"reason": "ok", "message": "", "bytes_written": bytes_written}

    try:
        return run_attempt()
    finally:
        if staged is not None:
            staging.release(staged)


# ---------------------------------------------------------------------------
# 2026-07-30 "no info sidecar, no preview image" fix -- a model downloaded
# through the search panel used to arrive with NEITHER: `stream_download`
# above writes only the model file. These two additions run ONLY after
# `stream_download` has ALREADY reached `"ok"` (the atomic rename already
# happened) -- see `finalize_successful_download`, `DownloadManager`'s own
# hook point below.
# ---------------------------------------------------------------------------

# A preview is a picture, not a model -- its own, deliberately small cap
# (8 MiB is generous for even an uncompressed PNG thumbnail), distinct from
# `DEFAULT_MAX_DOWNLOAD_BYTES` above.
DEFAULT_MAX_PREVIEW_BYTES = 8 * 1024 * 1024

# Only these three -- matching `local._PREVIEW_EXTS`'s dedicated
# `.preview.<ext>` slots exactly (`.preview.jpg` is that same set's bare
# `image/jpeg` alternate spelling; `.preview.jpeg` already covers it, so
# there's no reason to ever choose `.jpg` here). A response whose
# `Content-Type` isn't one of these three -- including no header at all --
# is refused: the extension is chosen from what the server SAID it sent,
# never guessed from the URL's own trailing characters (a URL is not a
# trustworthy signal for what bytes actually came back).
_PREVIEW_CONTENT_TYPES: Dict[str, str] = {
    "image/png": ".preview.png",
    "image/jpeg": ".preview.jpeg",
    "image/webp": ".preview.webp",
}


def _preview_extension_for_content_type(content_type: Any) -> Optional[str]:
    """A response's `Content-Type` header -> the matching `local.
    _PREVIEW_EXTS`-compatible extension, or `None` for anything else
    (missing header, or a media type we don't recognise as an image this
    package already knows how to find again). Parses the MEDIA TYPE only
    (split on the first `;`), same convention as `download.
    _is_html_content_type` above -- a trailing `charset=...` doesn't matter
    here either, though a real image response is not expected to carry one.

    🔒 2026-08-03 fix (Bug 2, "the extension is taken from a header that
    lied"): this is now `fetch_preview_image`'s FALLBACK, not its primary
    source of truth -- see `_sniff_media_type` below, which inspects the
    actual bytes first. Measured live: a Civitai CDN response served genuine
    WebP bytes (`RIFF....WEBP`) under `Content-Type: image/jpeg`, so a file
    saved as `.preview.jpeg` was actually a WebP container -- `/thumb` then
    derived `Content-Type: image/jpeg` from the (wrong) filename via
    `mimetypes.guess_type`, propagating the lie to the browser. This
    function's OWN behaviour is unchanged; it is simply consulted second now.
    """
    if not isinstance(content_type, str):
        return None
    media_type = content_type.split(";", 1)[0].strip().lower()
    return _PREVIEW_CONTENT_TYPES.get(media_type)


def _sniff_media_type(data: bytes) -> Optional[str]:
    """The media type `data`'s own bytes look like, by magic-number
    signature -- independent of whatever a `Content-Type` header claims.
    Returns one of `"image/jpeg"`/`"image/png"`/`"image/webp"`/`"image/gif"`,
    or `None` if the bytes don't match ANY signature this function
    recognises (never guessed -- an unrecognised prefix is `None`, not a
    best-effort guess).

    🔒 2026-08-03 fix (Bug 2): `fetch_preview_image` prefers THIS over the
    response's `Content-Type` header, falling back to the header only when
    `data` doesn't match any signature here at all -- a header is untrusted
    metadata the server attached, the bytes are the actual file. `image/gif`
    is deliberately recognised here even though `_PREVIEW_CONTENT_TYPES` has
    no `.preview.gif` slot (this package has never saved a GIF preview): a
    body that sniffs as GIF is KNOWN not to be one of the three formats we
    save, so the caller must refuse it outright rather than fall back to a
    header that could mislabel it as one of those three (the exact class of
    bug this fix closes) -- see `fetch_preview_image`'s own docstring for how
    the two functions compose.
    """
    if data.startswith(b"\xff\xd8"):
        return "image/jpeg"
    if data.startswith(b"\x89PNG"):
        return "image/png"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "image/webp"
    if data.startswith(b"GIF8"):
        return "image/gif"
    return None


def fetch_preview_image(
    url: Any,
    dest_model_path: str,
    *,
    max_bytes: int = DEFAULT_MAX_PREVIEW_BYTES,
    timeout: float = 30.0,
    opener: Optional[Callable[[str, float], Any]] = None,
) -> Optional[str]:
    """Best-effort: fetch `url` (a community-image URL the caller already
    holds from an earlier `/search` response -- see `civitai_search.py`'s
    `preview_url`/`civitai_parse.pick_gallery_image_url` -- NEVER a fresh
    API call made here) and save it as `<base>.preview.<ext>` next to
    `dest_model_path`, `ext` chosen from the response's own `Content-Type`
    (`local._PREVIEW_EXTS`-compatible). Returns the path written, or `None`
    for ANY failure -- never raises, and never leaves a partial file behind:
    this is a nice-to-have, never a second thing that can turn a successful
    model download into a reported failure (task's own "must never fail or
    delay the model download").

    docs/lora-loader-design.md §7c-iv, owner reversal 2026-07-31 ("save the
    ORIGINAL image on disk, downscale when SERVING it"): `url` is normalised
    through `civitai_parse.saved_preview_url` BEFORE the fetch, regardless
    of what transform (if any) it already carried -- untransformed
    `original=true` (today's own `preview_url`), an existing
    `anim=false,width=256` (the frontend hands back the URL of the
    candidate it's ALREADY displaying, which is level-filtered by
    construction -- see that function's own docstring for why this needs no
    second level check here), or anything else. That rewrite is TYPE-
    CONDITIONAL now, not one fixed size: a still lands on `original=true`
    (the untransformed source -- the owner's actual ask, so a future
    in-pack browser can show it full-size), while a video candidate still
    gets a poster-frame extraction (`anim=false,width=256`) -- `original=
    true` on a video returns the actual `video/mp4` (measured 2,768,985 B),
    which is unusable as a preview image and would never pass
    `_PREVIEW_CONTENT_TYPES` below anyway (belt and braces: see that map's
    own docstring for why no file gets written if one ever slipped
    through).

    `timeout` reuses `stream_download`'s own existing 30s default (a
    preview fetch getting the SAME patience Civitai's other endpoints get,
    not a shorter one invented for this) -- only `max_bytes` is a new,
    deliberately small cap of its own (a preview is not a model).

    SSRF guards: the INITIAL url is checked with `_is_safe_redirect` (HTTPS
    + a resolved address that isn't private/loopback/link-local/reserved/
    multicast/unspecified) rather than `is_allowed_download_url`'s tighter
    Civitai-API-host allowlist -- deliberately, because a community image is
    legitimately served from Civitai's own image CDN, a genuinely different
    host than the two API hosts (`civitai.com`/`civitai.red`) that allowlist
    exists to pin the MODEL download's initial URL to. This is exactly the
    same reasoning `_is_safe_redirect`'s own docstring already gives for why
    a REDIRECT target gets the looser check instead of the host allowlist --
    applied here one layer earlier, to the initial request, since this
    initial URL is itself a third-party CDN host by design, not a client-
    supplied one to pin down. `opener` (default `_default_download_opener`,
    the SAME one `stream_download` uses) installs the identical
    `_SafeRedirectHandler` for any redirect hop, so `_is_safe_redirect`/
    `_unsafe_ip` guard every hop of this fetch, not just the first one.

    🔒 2026-08-03 fix (a blank UNET thumbnail, diagnosed against the owner's
    live server): the read loop below now accumulates across as many
    `response.read()` calls as it takes rather than trusting one call to
    return the whole body (Bug 1 -- `HTTPResponse.read(n)` returns UP TO `n`
    bytes, not exactly `n`; measured, this had saved a 2,048,000-byte file
    for a WebP whose own RIFF header declared 5,584,420 bytes), and the
    saved extension is now chosen from the bytes themselves via
    `_sniff_media_type`, the header only as a fallback (Bug 2 -- the CDN
    served WebP bytes under `Content-Type: image/jpeg`). See those two
    functions' own docstrings for the full detail; existing truncated
    `.preview.*` files already on disk from before this fix are NOT
    repaired by it.
    """
    if not isinstance(url, str) or not url:
        return None
    url = civitai_parse.saved_preview_url(url)
    # Debug-only: the ACTUAL candidate URL this fetch is about to request,
    # after the type-conditional rewrite above -- the detail the task asks
    # for ("the chosen candidate URL for a preview"). No secret ever rides
    # on a preview-image URL, but `redact_url` (inside the formatter) is
    # applied uniformly anyway, same as every other URL this module logs.
    logs_mod.log_debug(_logger, logs_mod.format_preview_candidate_debug, url=url)
    if not _is_safe_redirect(url):
        return None

    opener = opener or _default_download_opener
    try:
        with opener(url, timeout) as response:
            try:
                headers = response.headers
                content_type = headers.get("Content-Type") if headers is not None else None
            except AttributeError:
                content_type = None
            # Bug 1 fix ("a single `read()` is not a whole body"):
            # accumulate across as many `read()` calls as it takes -- a
            # chunked response's `read(n)` returns UP TO `n` bytes, not
            # exactly `n`, so a single call can (and measurably did) return
            # only what happened to be buffered so far. Same loop shape as
            # `stream_download`'s own chunked read above; the cap is
            # enforced AS WE GO so a hostile/oversized response is
            # abandoned the instant it's known to exceed `max_bytes`,
            # never after buffering the whole thing.
            chunks = []
            total_read = 0
            while True:
                chunk = response.read(_CHUNK_SIZE)
                if not chunk:
                    break
                total_read += len(chunk)
                if total_read > max_bytes:
                    return None
                chunks.append(chunk)
            body = b"".join(chunks)
    except Exception:  # noqa: BLE001 - best-effort only, must never raise or block the download
        return None

    # Bug 2 fix ("the extension is taken from a header that lied"): prefer
    # what the bytes actually ARE over what the header claims -- see
    # `_sniff_media_type`'s own docstring. Falls back to the (untrusted)
    # header only when the bytes don't match any signature recognised there
    # at all.
    sniffed_type = _sniff_media_type(body)
    ext = _PREVIEW_CONTENT_TYPES.get(sniffed_type) if sniffed_type is not None else None
    if ext is None:
        ext = _preview_extension_for_content_type(content_type)
    if ext is None:
        return None

    preview_path = os.path.splitext(dest_model_path)[0] + ext
    # Bug 1 fix, part 2: the body is fully assembled and validated (size AND
    # extension) in memory before anything touches disk -- a preview is at
    # most `max_bytes` (default 8 MiB), so buffering it isn't the concern
    # `stream_download`'s multi-GB models have. The disk write itself still
    # goes through the SAME `.part`-then-`os.replace` pattern (`_cleanup_part`
    # reused from `stream_download` above) so a failure mid-WRITE (disk
    # full, permissions) can never leave a half-written
    # `<base>.preview.<ext>` sitting where a real preview is expected.
    part_path = part_path_for(preview_path)
    try:
        with open(part_path, "wb") as fh:
            fh.write(body)
        os.replace(part_path, preview_path)
    except OSError:
        _cleanup_part(part_path)
        return None
    return preview_path


def finalize_successful_download(
    dest_path: str,
    *,
    civitai_meta: Optional[Dict[str, Any]] = None,
    preview_url: Optional[str] = None,
    civitai_enabled: bool = True,
    preview_opener: Optional[Callable[[str, float], Any]] = None,
) -> None:
    """Best-effort finishing touches run ONLY after `stream_download` has
    ALREADY reached `"ok"` (the atomic rename already happened) -- writes
    the `.civitai.info` sidecar from data the caller already held (no
    network at all for this part), then fetches the community preview image
    the caller already has a URL for (one guarded network call, ONLY if
    `civitai_enabled`; `fetch_preview_image` itself normalises whatever URL
    it's handed via `civitai_parse.saved_preview_url` before fetching --
    type-conditional, see that function's own docstring). Never raises,
    and never turns a successful download into a reported
    failure -- every step here is independently best-effort.

    docs/lora-loader-design.md §7c-iv, "the sidecar's level applies at SAVE
    time, not display time": `preview_url` being falsy here means no
    candidate passed the caller's chosen browsing level -- correctly saves
    NOTHING (`if not preview_url: return` below), never a fallback to an
    unfiltered pick. And once a preview file exists, the overwrite policy
    right below means it is NEVER replaced later even if the level changes
    -- level-awareness lives entirely in what URL the caller sends, not in
    a second check made here.

    Overwrite policy (decided deliberately, not left implicit):
      - `.civitai.info` -- ALWAYS (over)written when `civitai_meta`
        translates to something non-empty
        (`civitai_parse.civitai_shape_from_search_meta`). This is our OWN
        exclusive file format -- no other tool writes `.civitai.info` (see
        `interop.py`) -- so there is no cross-tool ownership question, and
        data from a download the user just triggered is the freshest
        information available for this exact file.
      - the preview image -- ONLY written if NO preview already sits next
        to `dest_path` (`local.find_preview_path`, the SAME lookup the
        picker itself uses). Covers both "this is a re-download and we (or
        the user) already have one" and "another tool already dropped one
        there" (Civicomfy and ComfyUI Model Manager both use the identical
        `<base>.preview.<ext>` convention this package already reads, per
        `interop.py`'s own verification) -- never silently replace a file
        whose origin isn't known.

        2026-08-05 assessment (deliberately NOT applying `lookup.
        save_preview`'s new "replace only what's PROVEN corrupt" narrowing
        here): considered and left as a plain never-replace, not silently.
        `save_preview`'s own fix targets a MODEL that has been installed and
        looked up before, and whose preview was truncated by `3e02428`'s
        (now-fixed) bug -- the common, repeatedly-hit case, since a model
        gets looked up on every ⓘ-panel open. This function instead fires
        once, right after a FRESH download -- the model just landed on disk,
        so a pre-existing preview here is either from a rare re-download of
        an already-installed model (which the UI's own "already installed"
        gate makes uncommon in the first place) or from another tool having
        already dropped one. Proving corruption is only valuable if it is
        actually likely to be corrupt; that's a much colder path than the
        lookup one this task was actually reported against. Left alone for
        now -- worth revisiting only if a truncated-preview report is ever
        traced back to a fresh download instead.
    """
    if civitai_meta:
        translated = civitai_parse.civitai_shape_from_search_meta(civitai_meta)
        if translated:
            sidecar.write_sidecar(dest_path, translated)

    # Summary-level: exactly ONE "preview save" outcome line (task: "a
    # preview save (saved / skipped / failed)") -- every early `return`
    # below is a documented SKIP reason, and the one real fetch attempt at
    # the bottom reports `saved`/`failed` from what it actually returned.
    if not civitai_enabled:
        logs_mod.log_summary(_logger, logs_mod.format_preview_summary, status="skipped", detail="Civitai disabled")
        return
    if not preview_url:
        logs_mod.log_summary(_logger, logs_mod.format_preview_summary, status="skipped", detail="no preview URL")
        return
    if local.find_preview_path(dest_path) is not None:
        # something's already there -- ours or another tool's, never clobber it
        logs_mod.log_summary(_logger, logs_mod.format_preview_summary, status="skipped", detail="already present")
        return
    saved_path = fetch_preview_image(preview_url, dest_path, opener=preview_opener)
    if saved_path:
        logs_mod.log_summary(_logger, logs_mod.format_preview_summary, status="saved", detail=saved_path)
    else:
        logs_mod.log_summary(_logger, logs_mod.format_preview_summary, status="failed")


# ---------------------------------------------------------------------------
# Download queue with bounded concurrency, progress + cancel (§9).
# ---------------------------------------------------------------------------

# Hard bounds on the concurrency the owner may pick, and on how much we keep.
MIN_CONCURRENT = 1
MAX_CONCURRENT = 4
MAX_PENDING = 100
MAX_FINISHED = 50

_FINISHED_STATUSES = ("ok", "error", "cancelled")


def _is_finished(status: str) -> bool:
    """A job is finished once it is neither queued nor downloading. NOT a
    membership test against `_FINISHED_STATUSES`: a failed job's stored
    status is the DETAILED reason (`offline`, `too_large`, `incomplete`, ...)
    -- only `jobs()` folds those to `error` -- so the old test never matched
    them, and a failed row could be neither cleared nor pruned."""
    return status not in ("queued", "downloading")


def _same_path(a: Any, b: Any) -> bool:
    try:
        return os.path.normcase(os.path.abspath(a)) == os.path.normcase(os.path.abspath(b))
    except (TypeError, ValueError):
        return a == b


def _public_status(status: str) -> str:
    """The detailed outcome a job ends with (`too_large`, `key_required`,
    `offline`, `write_error`, ...) -> the five-value vocabulary `jobs()`
    exposes. `progress()` keeps reporting the detailed value."""
    if status in ("queued", "downloading", "ok", "cancelled"):
        return status
    return "error"


# The live speed/ETA shown while a job downloads.
SPEED_WINDOW_S = 8.0
# Samples closer together than this are merged, which is what bounds the
# sample memory (at most about `SPEED_WINDOW_S / _SPEED_SAMPLE_GAP_S` entries)
# however often progress is reported.
_SPEED_SAMPLE_GAP_S = 0.25
_SPEED_MIN_SPAN_S = 1.0
# Below this an ETA is noise ("412h left"), so none is given.
_ETA_MIN_BPS = 1024.0


class _SpeedMeter:
    """Rolling bytes/second over the last `SPEED_WINDOW_S`, from cumulative
    byte counts. NOT thread-safe: `DownloadManager` calls it under its lock.

    The first count is only a BASELINE: it is either a resumed `.part`'s
    offset (bytes that were already on disk) or a fresh transfer's first
    chunk, whose own duration is unknown. A count that goes backwards (a
    restart from zero) starts over the same way."""

    def __init__(self) -> None:
        self._samples: "collections.deque" = collections.deque()
        self._latest = 0
        self._advanced = False

    def add(self, now: float, count: int) -> None:
        if not self._samples or count < self._latest:
            self._samples.clear()
            self._samples.append((now, count))
            self._latest = count
            self._advanced = False
            return
        if count > self._latest:
            self._advanced = True
        self._latest = count
        self._trim(now)
        if now - self._samples[-1][0] >= _SPEED_SAMPLE_GAP_S:
            self._samples.append((now, count))

    def _trim(self, now: float) -> None:
        # Keep ONE sample at or before the window's start as the anchor.
        while len(self._samples) > 1 and self._samples[1][0] <= now - SPEED_WINDOW_S:
            self._samples.popleft()

    def speed(self, now: float) -> Optional[float]:
        """Evaluated against `now`, so a stalled transfer decays to 0.
        `None` until there is enough data to say anything."""
        if not self._advanced:
            return None
        self._trim(now)
        since, count = self._samples[0]
        span = now - since
        if span < _SPEED_MIN_SPAN_S:
            return None
        return (self._latest - count) / span


def _rate_fields(job: Dict[str, Any], now: float) -> Dict[str, Optional[int]]:
    """`speed_bps`/`eta_s` for `job`'s CURRENT phase (network bytes while
    downloading, copied bytes while saving); both `None` unless it is running
    and there are bytes still to come."""
    none: Dict[str, Optional[int]] = {"speed_bps": None, "eta_s": None}
    meter = job.get("meter")
    if job["status"] != "downloading" or meter is None:
        return none
    phase = job.get("phase")
    if phase == "verifying":
        return none
    done, total = (job["saved_bytes"], job["save_total"]) if phase == "saving" else (job["bytes"], job["total"])
    if total and done >= total:
        return none  # all bytes are in; only the finishing steps remain
    speed = meter.speed(now)
    if speed is None:
        return none
    eta = int(math.ceil((total - done) / speed)) if total and speed >= _ETA_MIN_BPS else None
    return {"speed_bps": int(round(speed)), "eta_s": eta}


_TIMING_JOB_KEYS = ("avg_bps", "read_s", "write_s", "finalize_s", "download_s", "verify_s", "save_s", "connections")


def _phase_fields(job: Dict[str, Any]) -> Dict[str, Any]:
    running = job["status"] == "downloading"
    return {
        "phase": job.get("phase") if running else None,
        "saved_bytes": job.get("saved_bytes") if running else None,
        "save_total": job.get("save_total") if running else None,
    }


def _accepts(fn: Callable[..., Any], name: str) -> bool:
    try:
        params = inspect.signature(fn).parameters.values()
    except (TypeError, ValueError):
        return False
    return any(p.name == name or p.kind == p.VAR_KEYWORD for p in params)


class DownloadManager:
    """A FIFO download queue with BOUNDED concurrency (§9), progress reported
    to the UI and a cancel. A single process-wide instance lives in `api.py`
    (`_DOWNLOAD_MANAGER`); this class itself has no aiohttp dependency and
    is directly constructible/testable with a fake `stream_fn`.

    Why this is not a contradiction of docs/lora-loader-design.md §9's "one
    download at a time (a serial queue)": what §9 actually requires is that
    a download NEVER blocks a graph run, degrades silently offline, and that
    our own traffic is rate-limited "since a stack of rows could fan out".
    That is a bound on fan-out, not serialism for its own sake. The default
    here is still ONE at a time (`max_concurrent=1`); the owner may raise it
    to at most `MAX_CONCURRENT` (4), and the pending queue is capped at
    `MAX_PENDING` -- so fan-out stays bounded, which is the point of §9.

    Every transfer runs on its own background `threading.Thread` (NOT the
    aiohttp executor pool `api.py`'s routes use for their own I/O) -- a
    download can run far longer than any single HTTP request/response
    cycle, so `start()` returns immediately; `progress()`/`cancel()`/
    `jobs()` are separate, later requests that read/signal jobs by id.

    Concurrency model: ALL shared state (`_jobs`, `_queue`, `_running`,
    `_max_concurrent`) is only touched under `_lock`, and the lock is NEVER
    held across I/O (`stream_fn` and `finalize_successful_download` run
    outside it). Per-job state (cancel event, progress counters) lives on
    the job record, never on the manager, and every callback compares the
    record by IDENTITY before writing, so a stale thread can never write
    into a newer job that reused its id. Promotion from queued to running
    happens in `_pump_locked`, the single place that enforces the cap, so a
    finishing job and a concurrent `start()` cannot jointly exceed it.
    """

    def __init__(
        self,
        max_concurrent: int = 1,
        *,
        stream_fn: Optional[Callable[..., Dict[str, Any]]] = None,
        staging: Optional[staging_mod.StagingPolicy] = None,
        preview_opener: Optional[Callable[[str, float], Any]] = None,
        clock: Callable[[], float] = time.monotonic,
    ):
        self._lock = threading.Lock()
        self._clock = clock  # monotonic; only for the speed/ETA maths
        self._staging = staging or staging_mod.StagingPolicy()
        if stream_fn is None:  # the live downloader: parallel pieces + staging
            stream_fn = functools.partial(
                stream_download, max_connections=segmented.MAX_CONNECTIONS_PER_FILE, staging=self._staging,
            )
        self._stream_fn = stream_fn
        self._reports_phase = _accepts(stream_fn, "phase_cb")
        # The one seam a test injects a fake image-fetch opener through
        # (`finalize_successful_download`'s own `preview_opener` param) --
        # `None` (the default, same as everywhere else in this module) means
        # "use the real network", via `fetch_preview_image`'s own default.
        self._preview_opener = preview_opener
        self._max_concurrent = self._clamp(max_concurrent, MIN_CONCURRENT)
        self._jobs: Dict[str, Dict[str, Any]] = {}
        self._queue: "collections.deque[Dict[str, Any]]" = collections.deque()
        self._running: set = set()  # ids (`id(job)`) of jobs holding a slot
        self._seq = 0

    # -- helpers ---------------------------------------------------------

    @staticmethod
    def _clamp(n: Any, fallback: int) -> int:
        """`n` clamped to `MIN_CONCURRENT..MAX_CONCURRENT`; anything that
        isn't a real number (None, "x", bool) yields `fallback`."""
        if isinstance(n, bool) or not isinstance(n, (int, float)):
            return fallback
        try:
            value = int(n)
        except (ValueError, OverflowError):
            return fallback
        return max(MIN_CONCURRENT, min(MAX_CONCURRENT, value))

    def set_max_concurrent(self, n: Any) -> int:
        """Set the concurrency limit (clamped to 1..4; a non-number leaves
        the current value) and return the value actually in force. Raising
        it immediately starts queued jobs up to the new limit."""
        with self._lock:
            self._max_concurrent = self._clamp(n, self._max_concurrent)
            value = self._max_concurrent
            self._pump_locked()
        return value

    def _pending_count_locked(self) -> int:
        return sum(1 for job in self._queue if job["status"] == "queued")

    def _prune_finished_locked(self) -> None:
        """Keep only the newest `MAX_FINISHED` finished entries."""
        finished = [j for j in self._jobs.values() if _is_finished(j["status"])]
        excess = len(finished) - MAX_FINISHED
        if excess <= 0:
            return
        finished.sort(key=lambda j: (j["finished_at"] or 0.0, j["seq"]))
        for job in finished[:excess]:
            if self._jobs.get(job["job_id"]) is job:
                del self._jobs[job["job_id"]]

    def _pump_locked(self) -> None:
        """Promote queued jobs while there is a free slot. MUST be called
        with `_lock` held; it is the only place a job becomes `downloading`,
        which is what keeps the cap exact."""
        while self._queue and len(self._running) < self._max_concurrent:
            job = self._queue.popleft()
            if job["status"] != "queued":
                continue  # cancelled while waiting -- never starts
            job["status"] = "downloading"
            job["started_at"] = time.time()
            job["meter"] = _SpeedMeter()  # fresh per run, so a retry starts clean
            job.update({"phase": "downloading", "saved_bytes": None, "save_total": None})
            self._running.add(id(job))
            thread = threading.Thread(
                target=self._run, args=(job,),
                name=f"model-browser-download-{job['job_id']}", daemon=True,
            )
            try:
                thread.start()
            except RuntimeError as exc:  # can't spawn a thread -- fail the job, free the slot
                self._running.discard(id(job))
                job["status"] = "offline"
                job["message"] = f"Could not start the download thread: {exc}"
                job["finished_at"] = time.time()
        self._prune_finished_locked()

    def _run(self, job: Dict[str, Any]) -> None:
        job_id = job["job_id"]

        def progress_cb(bytes_written: int, total: Optional[int]) -> None:
            with self._lock:
                if self._jobs.get(job_id) is job:
                    job["bytes"] = bytes_written
                    job["total"] = total
                    job["meter"].add(self._clock(), bytes_written)

        def phase_cb(phase: str, done: int, total: Optional[int]) -> None:
            with self._lock:
                if self._jobs.get(job_id) is not job:
                    return
                if job["phase"] != phase:
                    job["phase"] = phase
                    job["meter"] = _SpeedMeter()  # speed/ETA never mix phases
                if phase == "saving":
                    job["saved_bytes"], job["save_total"] = done, total
                    job["meter"].add(self._clock(), done)

        result: Dict[str, Any] = {"reason": "offline", "message": "Download failed.", "bytes_written": 0}
        try:
            try:
                extra: Dict[str, Any] = {}
                if job.get("sha256"):
                    extra["expected_sha256"] = job["sha256"]
                if self._reports_phase:
                    extra["phase_cb"] = phase_cb
                result = self._stream_fn(
                    job["url"], job["dest_path"],
                    max_size_bytes=job["max_size_bytes"],
                    timeout=job["timeout"],
                    progress_cb=progress_cb,
                    should_cancel=job["cancel_event"].is_set,
                    **extra,
                )
                if not isinstance(result, dict) or "reason" not in result:
                    result = {"reason": "offline", "message": "Download failed.", "bytes_written": 0}
            except Exception as exc:  # noqa: BLE001 - a raising stream_fn ends THIS job, never wedges the queue
                result = {"reason": "offline", "message": f"Download failed ({_describe_exc(exc)}).", "bytes_written": 0}
            if result.get("reason") == "ok":
                # `finalize_successful_download` is itself designed to never
                # raise (see its own docstring -- every step inside it is
                # independently best-effort). This `try/except` is defense-
                # in-depth ON TOP of that, not a substitute for it: a latent
                # bug escaping here must still never stop the job's status
                # below from being set to the download's own real outcome --
                # a successful download must NEVER be left stuck reporting
                # `"downloading"` forever because of a finishing-touches bug
                # that has nothing to do with the download itself.
                try:
                    finalize_successful_download(
                        job["dest_path"],
                        civitai_meta=job["civitai_meta"],
                        preview_url=job["preview_url"],
                        civitai_enabled=job["civitai_enabled"],
                        preview_opener=self._preview_opener,
                    )
                except Exception:  # noqa: BLE001 - never let this affect the download's own reported outcome
                    pass
        finally:
            # Runs for ANY exit (even BaseException): free the slot and pump,
            # so a dying job can never leave the queue stuck behind it.
            with self._lock:
                if self._jobs.get(job_id) is job:
                    job["status"] = result.get("reason", "offline")
                    job["message"] = result.get("message", "")
                    job["bytes"] = result.get("bytes_written", job["bytes"])
                    job["finished_at"] = time.time()
                    for key in _TIMING_JOB_KEYS:
                        job[key] = result.get(key)
                self._running.discard(id(job))
                self._pump_locked()

    # -- public API ------------------------------------------------------

    def start(
        self,
        job_id: str,
        url: str,
        dest_path: str,
        *,
        max_size_bytes: int = DEFAULT_MAX_DOWNLOAD_BYTES,
        timeout: float = 30.0,
        civitai_meta: Optional[Dict[str, Any]] = None,
        preview_url: Optional[str] = None,
        civitai_enabled: bool = True,
        meta: Optional[Dict[str, Any]] = None,
        url_factory: Optional[Callable[[], str]] = None,
        sha256: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Enqueue `job_id`. Never refuses as busy and never blocks on the
        transfer: returns `{"reason": "started"|"queued", "message": "",
        "job_id": job_id}`, or `{"reason": "queue_full", ..., "job_id":
        None}` once `MAX_PENDING` jobs are already waiting. The job runs
        immediately if a slot is free, else FIFO as slots free up.

        `meta` is DISPLAY data only: stored verbatim, echoed by `jobs()`,
        and never consulted for a path, a URL or any decision.

        Re-using the id of a job that is still queued/downloading returns
        that job's current state instead of creating a second one; re-using
        the id of a FINISHED job replaces it with a fresh record (the old
        thread, if any, is identity-checked and can no longer write to it).

        `civitai_meta`/`preview_url`/`civitai_enabled` (2026-07-30 "no info
        sidecar, no preview image" fix) are threaded straight through to
        `finalize_successful_download`, run on the job's own background
        thread immediately after `stream_fn` reports `"ok"` -- never for any
        other outcome (`api.py`'s `download_start_impl` docstring has the
        full payload-level contract). Running it on that thread (rather than
        the aiohttp event loop) means it can never stall ComfyUI's HTTP/WS
        server; it does mean a poll can see `"downloading"` a little longer
        than the bytes-on-disk moment while the (timeout-bounded, best-
        effort) finalize step runs.

        `url_factory` (optional) rebuilds the fetch URL -- INCLUDING the
        credential, resolved at call time -- for `retry()`: the user may have
        added an API key after a `key_required` failure. `sha256` (optional)
        is the file's expected digest, verified on RESUMED and multi-part
        transfers.

        Refuses (`already_queued`) when ANOTHER queued/downloading job
        already targets the same `dest_path`: two writers on one `.part`
        would corrupt it.
        """
        with self._lock:
            existing = self._jobs.get(job_id)
            if existing is not None and existing["status"] in ("queued", "downloading"):
                return {"reason": "started" if existing["status"] == "downloading" else "queued", "message": "", "job_id": job_id}
            if self._dest_busy_locked(dest_path, exclude=job_id):
                return self._dest_busy_result()

            will_run_now = len(self._running) < self._max_concurrent and not self._queue
            if not will_run_now and self._pending_count_locked() >= MAX_PENDING:
                return {"reason": "queue_full", "message": f"The download queue is full ({MAX_PENDING} waiting).", "job_id": None}

            self._seq += 1
            job: Dict[str, Any] = {
                "job_id": job_id, "status": "queued", "bytes": 0, "total": None, "message": "",
                "meta": meta if isinstance(meta, dict) else None,
                "created_at": time.time(), "started_at": None, "finished_at": None,
                "seq": self._seq, "cancel_event": threading.Event(),
                "url": url, "dest_path": dest_path, "max_size_bytes": max_size_bytes, "timeout": timeout,
                "civitai_meta": civitai_meta, "preview_url": preview_url, "civitai_enabled": civitai_enabled,
                "url_factory": url_factory, "sha256": sha256 if isinstance(sha256, str) and sha256 else None,
            }
            self._jobs[job_id] = job
            self._queue.append(job)
            self._pump_locked()
            return {"reason": "started" if job["status"] == "downloading" else "queued", "message": "", "job_id": job_id}

    def _dest_busy_locked(self, dest_path: str, *, exclude: Optional[str] = None) -> bool:
        return any(
            j["job_id"] != exclude and not _is_finished(j["status"]) and _same_path(j["dest_path"], dest_path)
            for j in self._jobs.values()
        )

    @staticmethod
    def _dest_busy_result() -> Dict[str, Any]:
        return {"reason": "already_queued", "message": "This file is already downloading or queued.", "job_id": None}

    def retry(self, job_id: Any) -> Dict[str, Any]:
        """Re-queue a FINISHED `error`/`cancelled` job -- the SAME record
        (same `job_id`), so the UI row updates in place. Status goes back to
        `queued`, `message` is cleared, `bytes` becomes the size of the kept
        `.part` (0 when there is none or it can't be resumed -- the transfer
        itself decides, and starts over by itself when it must).

        Returns `start`'s shape (`{"reason": "started"|"queued", "message",
        "job_id"}`) or `{"reason": <unknown_job|not_retryable|queue_full|
        already_queued|already_installed>, "message", "job_id": None}`.
        Respects the pending-queue cap and the concurrency limit exactly like
        `start`, and refuses while another job targets the same file.

        The fetch URL is rebuilt through the job's `url_factory` (so the
        CURRENT API key is used); the I/O it does runs outside the lock.
        """
        with self._lock:
            job = self._jobs.get(job_id) if isinstance(job_id, str) else None
            if job is None:
                return {"reason": "unknown_job", "message": "No such download job.", "job_id": None}
            if _public_status(job["status"]) not in ("error", "cancelled"):
                return {"reason": "not_retryable", "message": "Only a failed or cancelled download can be retried.", "job_id": None}
            factory = job.get("url_factory")
            dest_path = job["dest_path"]

        # Outside the lock: filesystem + key lookups.
        if os.path.isfile(dest_path):
            return {"reason": "already_installed", "message": "This file is already on disk.", "job_id": None}
        new_url = None
        if callable(factory):
            try:
                new_url = factory()
            except Exception:  # noqa: BLE001 - fall back to the stored URL
                new_url = None
        kept = _kept_bytes(part_path_for(dest_path))
        staged = self._staging.staged_path(dest_path, _source_id(job["url"]))
        if not kept and staged:
            kept = _kept_bytes(staged)

        with self._lock:
            if self._jobs.get(job_id) is not job or _public_status(job["status"]) not in ("error", "cancelled"):
                return {"reason": "not_retryable", "message": "Only a failed or cancelled download can be retried.", "job_id": None}
            if self._dest_busy_locked(dest_path, exclude=job_id):
                return self._dest_busy_result()
            will_run_now = len(self._running) < self._max_concurrent and not self._queue
            if not will_run_now and self._pending_count_locked() >= MAX_PENDING:
                return {"reason": "queue_full", "message": f"The download queue is full ({MAX_PENDING} waiting).", "job_id": None}
            if isinstance(new_url, str) and new_url:
                job["url"] = new_url
            self._seq += 1
            job["seq"] = self._seq
            job["status"] = "queued"
            job["message"] = ""
            job["bytes"] = kept
            job["created_at"] = time.time()
            job["started_at"] = None
            job["finished_at"] = None
            job["meter"] = None
            for key in _TIMING_JOB_KEYS:
                job[key] = None
            job["cancel_event"] = threading.Event()  # the old one may be set (a cancelled job)
            self._queue.append(job)
            self._pump_locked()
            return {"reason": "started" if job["status"] == "downloading" else "queued", "message": "", "job_id": job_id}

    def jobs(self) -> Dict[str, Any]:
        """Every known job, newest first -- `{"jobs": [{"job_id", "status",
        "bytes", "total", "message", "meta", "created_at", "started_at",
        "finished_at", "speed_bps", "eta_s", "avg_bps", "read_s", "write_s",
        "finalize_s", "download_s", "verify_s", "save_s", "connections",
        "phase", "saved_bytes", "save_total"}]}`, `status` one of `queued|downloading|ok|error|
        cancelled` (the detailed failure reason is in `message`; `progress()`
        keeps the detailed status). `speed_bps`/`eta_s` are only set while
        downloading, as are `phase` (`downloading|verifying|saving`) and the
        save progress; the timing keys only once a run has finished."""
        with self._lock:
            now = self._clock()
            ordered = sorted(self._jobs.values(), key=lambda j: j["seq"], reverse=True)
            return {"jobs": [
                {
                    "job_id": j["job_id"], "status": _public_status(j["status"]),
                    "bytes": j["bytes"], "total": j["total"], "message": j["message"],
                    "meta": j["meta"], "created_at": j["created_at"],
                    "started_at": j["started_at"], "finished_at": j["finished_at"],
                    **_rate_fields(j, now),
                    **_phase_fields(j),
                    **{key: j.get(key) for key in _TIMING_JOB_KEYS},
                }
                for j in ordered
            ]}

    def clear_finished(self) -> Dict[str, Any]:
        """Drop every finished (ok/error/cancelled) entry; queued and
        running jobs are untouched. Returns `{"cleared": n}`."""
        with self._lock:
            done = [jid for jid, j in self._jobs.items() if _is_finished(j["status"])]
            for jid in done:
                del self._jobs[jid]
            return {"cleared": len(done)}

    def progress(self, job_id: Any) -> Dict[str, Any]:
        """The current state of `job_id` -- `{"reason": "ok", "status":
        "queued"|"downloading"|"ok"|"cancelled"|"too_large"|"key_required"|
        "offline"|"write_error", "bytes": int, "total": int|None, "message":
        str, "speed_bps": int|None, "eta_s": int|None, "phase": str|None,
        "saved_bytes": int|None, "save_total": int|None}`, or
        `{"reason": "unknown_job"}` if `job_id` isn't a job this
        manager knows about (never started, or pruned/cleared)."""
        with self._lock:
            job = self._jobs.get(job_id) if isinstance(job_id, str) else None
            if job is None:
                return {"reason": "unknown_job", "message": "No such download job."}
            return {
                "reason": "ok", "status": job["status"], "bytes": job["bytes"], "total": job["total"],
                "message": job["message"], **_rate_fields(job, self._clock()), **_phase_fields(job),
            }

    def cancel(self, job_id: Any) -> Dict[str, Any]:
        """Cancel `job_id`. A QUEUED job is dropped on the spot (status
        `cancelled`, it never starts). A RUNNING one has its cancel event
        set -- the transfer notices (`should_cancel()`) at its next chunk
        boundary and cleans up its own `.part` file; this method itself
        returns immediately, it does not wait for the thread to stop."""
        with self._lock:
            job = self._jobs.get(job_id) if isinstance(job_id, str) else None
            if job is None:
                return {"reason": "unknown_job", "message": "No such download job."}
            if job["status"] == "queued":
                job["status"] = "cancelled"
                job["message"] = "Download cancelled."
                job["finished_at"] = time.time()
                try:
                    self._queue.remove(job)
                except ValueError:
                    pass
                self._prune_finished_locked()
            else:
                job["cancel_event"].set()
            return {"reason": "cancelling", "message": "Cancelling…"}


__all__ = (
    "DEFAULT_MAX_DOWNLOAD_BYTES",
    "ALLOWED_MODEL_EXTENSIONS",
    "sanitize_filename",
    "validate_subfolder",
    "resolve_destination_path",
    "destinations_for_kind",
    "destination_exists",
    "installed_path",
    "part_path_for",
    "part_meta_path_for",
    "is_allowed_download_url",
    "stream_download",
    "DEFAULT_MAX_PREVIEW_BYTES",
    "fetch_preview_image",
    "finalize_successful_download",
    "DownloadManager",
    "MIN_CONCURRENT",
    "MAX_CONCURRENT",
    "MAX_PENDING",
    "MAX_FINISHED",
)
