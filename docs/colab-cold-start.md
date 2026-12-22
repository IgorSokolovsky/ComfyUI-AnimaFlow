# Colab cold start — measurements and the staging plan

Status: **pip fixed and confirmed; pre-warm built, measured once, retuned.** L4, 2026-12-17.
Numbers come from the launcher's own `⏱` instrumentation and ComfyUI's import table,
not from reading code — an earlier round of code-reading ranked the causes wrong.

## What a cold start actually costs

| Phase | Time | Share |
|---|---|---|
| ComfyUI boot → `:8188` | **~33 min** | 87% |
| `pip` ComfyUI requirements | 4m 28s | 13% |
| clone ComfyUI (109 MB) | 7.5s | 0.4% |
| checkout / symlinks | <2s | — |

The 109 MB clone, which looked like an obvious target, is **7.5 seconds**. Don't touch it.

`pip` is **fixed and measured** (cold start, 2026-12-17):

| pip step | before | after |
|---|---|---|
| main requirements pass | 4m 28s | **51.1s** |
| `workflow-templates --no-deps` | — | 0.9s |
| `core` + `json` | — | 2.2s |
| **total** | **268s** | **54.2s** |

Bootstrap overall: ~4m 37s → **~66s**. 659 MB of workflow-template *media* no longer
installed (`SKIP_TEMPLATE_MEDIA`), and `PIP_CACHE` off Drive.

**Thumbnails restored at launch (2026-12-22).** Skipping the media cost the templates
browser every thumbnail — each `/templates/*.webp` 404s. They come back without the
bootstrap paying for them: `start_template_media_install` fetches the media packages
in a background thread the moment Launch is pressed, overlapping the Drive pre-warm,
and `finish_template_media_install` collects it just before ComfyUI starts (waiting at
most `TEMPLATE_MEDIA_WAIT_S`, then starting without it).

It cannot run *after* launch, which was the first idea: ComfyUI builds its `/templates/`
asset map once at server start (`FrontendManager.template_asset_map`, which stats every
asset) and serves only that frozen map, so media installed later is invisible until a
restart. It goes to local disk, not Drive `py_deps`, because that same startup map
stats all 1,090 media files, which is free locally and unmeasured on FUSE. The media is
now ~1.4 GB of wheels across 8 packages (it grows), about 8 s of network at the speeds
above. Set `TEMPLATE_MEDIA_AT_LAUNCH = False` to turn it off.

The cache move is settled beyond argument by the same log: wheels came off PyPI at
**159–194 MB/s**, against ~3.2 MB/s reading our own cache back over Drive FUSE. A
"cache" on Drive was costing roughly fifty times what it saved.

Expected noise: pip prints an `ERROR:` block listing the seven media packages as not
installed. The dependency graph is deliberately incomplete; the install succeeds. The
launcher logs a line saying so, rather than suppressing it with `--no-warn-conflicts`,
which would also hide a real conflict. Anything else in the session that runs pip
(ComfyUI-Manager's prestartup, a node pack install) will print the same block.

Everything left is the boot.

## The boot is file-open latency, not computation

Custom-node import times, 32m 45s total:

| pack | time |
|---|---|
| was-node-suite-comfyui | 1338.4s (68%) |
| ComfyUI-RMBG | 233.3s |
| ComfyUI-Pixaroma | 92.6s |
| ComfyUI-Manager | 53.0s |
| **ComfyUI-AnimaFlow** | **52.3s** |
| Civicomfy | 43.1s |
| ComfyUI-Crystools | 40.6s |
| 7 more | ~111s |

Two independent proofs that this is I/O, not Python:

1. **AnimaFlow takes 52 seconds.** It is pure Python, a few dozen small files, no heavy
   imports. There is no computation there to be slow.
2. **WAS reports `749 nodes from 731 modules in 684538 ms`** — **0.94 s per module**.
   That is a per-file round trip, repeated 731 times.

`custom_nodes` is a symlink to Drive, so every module import is a cold FUSE read.
`py_deps` is on Drive too (hydra imported from there in the same log).

### The decisive measurement

**A Stop + Launch in the same runtime boots in 25.5 seconds** (launcher's own `⏱`), with
9.7s of that in custom-node imports. Same files, same symlinks, same packs, same Drive —
the only difference is that the files are warm. Measured side by side:

| pack | cold | warm | ratio |
|---|---|---|---|
| was-node-suite-comfyui | 1338.4s | **4.9s** | 273× |
| ComfyUI-RMBG | 233.3s | 1.4s | 167× |
| ComfyUI-Pixaroma | 92.6s | 0.4s | 232× |
| ComfyUI-Manager | 53.0s | 0.5s | 106× |
| ComfyUI-AnimaFlow | 52.3s | 0.2s | 261× |
| Civicomfy | 43.1s | 0.3s | 144× |
| ComfyUI-Crystools | 40.6s | 0.6s | 68× |
| rgthree-comfy | 27.4s | 0.1s | 274× |
| **total imports** | **1964.8s** | **9.7s** | **202×** |

WAS's own counter says it cleanest: `749 nodes from 731 modules` in **684538 ms cold vs
2496 ms warm** — 937 ms per module against 3.4 ms. Identical work, 274× apart.

So **~33 minutes is the cost of reading each file for the first time**, and the Python
work behind all of it is worth ten seconds. That bounds the achievable win precisely: get
the bytes to the runtime once, cheaply, and boot approaches 25s.

It also reframes the fix. The problem is not "Drive is slow"; it is **thousands of cold,
serial, latency-bound round trips**. Anything that converts those into one bulk transfer
wins, whether or not the files end up on local disk.

## Options

### A. Pre-warm the cache in parallel — **BUILT**
`prewarm_drive()` in the launcher, run once per runtime immediately before ComfyUI
starts. Reads every import-relevant file under `custom_nodes` and `py_deps` with 64
workers and discards the bytes; the imports then hit a warm cache.

The **directory walk is parallel too**, which is the part that is easy to get wrong: a
serial `os.walk` over Drive is itself thousands of round trips and would hand back much
of the win. Workers list a directory and queue its children onto the same pool; no task
ever waits on another's future, so a saturated pool cannot deadlock.

Scoped deliberately: only extensions the import machinery opens (`.py`, `.pyc`, `.so`,
`.json`, …). Web assets are served later on demand, so warming them buys nothing for boot.
`__pycache__` is **not** skipped — Python prefers `.pyc`, so skipping it would leave the
real import path cold. Files over 64 MB are skipped (model weights are never imported),
and `.git`/`node_modules` are not descended into. A 600s cap and a fully non-raising error
path mean a bad warm-up costs time and nothing else.

Known limit: files inside `*.dist-info` have no extension, so package metadata is not
warmed. Plain imports don't read it; entry-point lookups do. Left out until measured.

- **Keeps the current layout.** `custom_nodes` stays a symlink to Drive, so pack-local
  writes (WAS's `was_suite_settings.json`, anything a pack stores beside itself) still
  persist, and nothing about `sync_packs` changes.
- Cheap to try, trivial to revert, and the `⏱` line measures it directly.
- **Risk:** relies on the warmed cache surviving until import. RAM is 54 GB here and the
  pack tree is far smaller, so page cache should hold it — but this is the assumption to
  verify, and the reason this is a measurement, not a conclusion.
- **The warm restart is proof this works in principle**: the warm run reads the same files
  from the same Drive mount and pays ~nothing. Nothing has to move for the cost to vanish;
  the bytes only have to arrive once. The open question is purely how fast a deliberate
  bulk/parallel read can do what 33 minutes of serial, one-file-at-a-time imports did.
- Note `py_deps` is in `sys.path` and on Drive (hydra imports from there in both logs), so
  Python's import machinery stats that Drive directory too. Include it in the warm-up.

### B. Stage enabled packs to local disk
`rsync` Drive → `/content/custom_nodes` at launch; point ComfyUI at the local copy.

- Strictly faster than A at import time (local disk, no FUSE at all).
- **Also makes `enabled: false` mean something.** Today a disabled pack still sits in the
  Drive folder and ComfyUI imports it regardless — the launcher's own enable toggle does
  not affect what boots. Staging only enabled packs fixes that.
- **Cost: pack-local writes stop persisting.** Code comes from git so that is fine;
  per-pack settings files written inside the pack directory are lost each session.
  `user/` is separately symlinked to Drive, so ComfyUI-Manager's config is unaffected.
- Open question: `py_deps` size. Copying several GB per boot could eat the win; measure
  before including it.

### C. Drop packs that aren't used
`was-node-suite-comfyui` alone is **22 minutes** of the 33. If it isn't needed, removing
it is the single largest win available and costs nothing to implement.

This is a user decision, not an engineering one — but note that until option B lands,
"disabling" it in the launcher does **not** stop ComfyUI importing it. It has to leave the
Drive `custom_nodes` folder.

## Suggested order

### First measured pre-warm run (64 workers) — worked, didn't finish

| | |
|---|---|
| warmed | 40950 files, 6806 dirs, 1445 MB |
| rate | 68 files/s (2.4 MB/s, avg file 36 KB) |
| result | hit the 600s cap with work left |
| boot after | 16m 11s (from ~33 min) |

The split in the import table is the proof it works, and the proof it didn't finish:

| pack | cold | after partial warm |
|---|---|---|
| ComfyUI-Pixaroma | 92.6s | **0.3s** |
| ComfyUI-AnimaFlow | 52.3s | **0.2s** |
| ComfyUI-Crystools | 40.6s | **6.8s** |
| was-node-suite | 1338.4s | 505.8s |
| ComfyUI-RMBG | 233.3s | 122.6s |

Packs it reached are at warm speed. Packs it didn't are not. Nothing is wrong with the
mechanism — it ran out of budget.

**The rate scales linearly with workers.** 68 files/s across 64 workers is 1.07 files/s
each, which is exactly the ~0.94s per-file latency a serial cold import pays. 64 workers
bought ~64×, so Drive is not throttling; this is pure latency and concurrency is the dial.
Retuned to **256 workers** (projected ~273 files/s, ~150s for the files seen) with a 900s
cap.

Roots are now warmed **in order, each to completion** — `custom_nodes` before `py_deps` —
so if the cap ever does bite, it is the less critical root that loses. Under the old
all-at-once walk the two interleaved and the cap cut across both.

### Second measured run (256 workers, was-node-suite removed) — finished

| | |
|---|---|
| pre-warm | **4m 46s** — completed, no cap |
| &nbsp;&nbsp;`custom_nodes` | 1995 files, 40 MB, 16s (124 files/s) |
| &nbsp;&nbsp;`py_deps` | 39231 files, 1402 MB, **270s** (145 files/s) |
| boot → `:8188` | **3m 24s** (from ~33 min) |
| **launch total** | **~8m 10s** |

Two things changed at once — 256 workers and dropping was-node-suite — so they can't be
cleanly separated. What the file counts do say: the totals barely moved (40950 capped
before, 41226 complete now), so WAS was a small share of FILES and a huge share of
*modules*. Its removal bought import time; the extra workers bought warm-up throughput.

**Concurrency has gone sublinear.** 64 workers gave 68 files/s; 256 gave 144. 4× the
workers for 2.1× the rate — Drive is pushing back now. 512 would likely add ~1.3×, not 2×,
so more workers is no longer the lever. **Fewer files is.**

### What is left, and it is no longer Drive

Boot is 204s, and two thirds of it is one pack:

| | |
|---|---|
| ComfyUI-Manager import | 69.9s |
| ComfyUI-Manager prestartup | 62.1s |
| ComfyUI-RMBG | 32.4s |
| the other 11 packs, together | 11.2s |
| torch / CUDA / security scan | ~28s |

Manager's 132s is **network and pip, not FUSE** — it fetches five registry JSONs
(`custom-node-list`, `extension-node-map`, `github-stats`, `model-list`, `api.comfy.org`)
and runs a pip install at prestartup, every boot. Pre-warming cannot touch it. Manager's
own `network_mode` / update-check settings are where that goes, not this launcher.

### Settled: warming `py_deps` is worth it, by a wide margin

Run both ways, same machine, same day:

| | py_deps warmed | py_deps cold |
|---|---|---|
| pre-warm | 286s | 17.3s |
| boot | **204s** | **1086s** (18m 06s) |
| total | **490s** | 1103s |

270s of warming buys back ~880s of boot. Dropping it was **2.25× worse**. Per pack:

| pack | warm | cold | |
|---|---|---|---|
| ComfyUI-Impact-Pack | 0.7s | **184.4s** | ×263 |
| ComfyUI-Crystools | 6.1s | 42.3s | ×7 |
| ComfyUI-RMBG | 32.4s | 108.4s | ×3 |
| ComfyUI-Manager | 69.9s | 73.6s | ×1 |
| ComfyUI-AnimaFlow | 0.2s | 0.2s | ×1 |

The prediction going in was "boot rises to 5–7 minutes". It rose to **18**. The intuition
that 39000 files must contain mostly waste is wrong in a way worth naming: the files that
matter cannot be picked out ahead of time, and the ones that look optional (Impact-Pack
was 0.7s and looked like it depended on nothing) are the ones that collapse.

**Don't drop `PY_DEPS` from `PREWARM_PATHS` again without re-running this comparison.**

That same table also settles ComfyUI-Manager: 69.9s warm, 73.6s cold — **flat**, while
everything around it moved by 10–260×. Manager is not a Drive problem. It is network and
pip, and pre-warming will never touch it.

### Where it stands

| | original | now |
|---|---|---|
| bootstrap | ~4m 37s | **~80s** |
| launch (pre-warm + boot) | ~33 min | **~8m 10s** |
| **cold start, end to end** | **~37 min** | **~9m 30s** |

### ComfyUI-Manager's ~132s, read from its source

Two independent costs, and only one of them was ours.

**Prestartup, 62s — our bug, fixed.** `prestartup_script.py` checks that
`git`/`toml`/`rich`/`chardet`/`nh3` import and, on `ModuleNotFoundError`, runs
`pip install -r requirements.txt` with **no `--target`** — so they land in the runtime's
site-packages, which Colab wipes. The check therefore failed on every cold start.

It was missed because Manager is cloned by `bootstrap_env`, not listed in `node_packs`,
and `install_all_reqs` only walks that list. Every other pack's deps were persisted to
Drive; Manager's never were. `bootstrap_env` now installs them into `PY_DEPS` too.

That 62s was flat at 62.0s / 62.1s across the warm and cold `py_deps` runs — which is how
we knew it was pip and network rather than FUSE, before reading a line of Manager's code.

**Import, ~70s — Manager's own design, a user choice.** It fetches five registries at
startup (`custom-node-list`, `extension-node-map`, `github-stats`, `model-list`,
`api.comfy.org/nodes`). From `manager_core.py`:

```python
'network_mode': 'public',   # public | private | offline
'db_mode':      'cache',    # local | cache | remote
...
if get_config()['network_mode'] != 'public':
    dont_wait = True
```

Anything other than `public` sets `dont_wait`, so startup stops blocking on those
fetches. `offline` additionally serves everything from the local cache. The cost is live
node-registry data: Manager can't show or install new nodes until it's back on `public`.

Config lives at `ComfyUI/user/__manager/config.ini`, and `user/` is symlinked to Drive, so
the setting persists across runtimes. **Not changed here — it trades away functionality,
so it's the owner's call.**

### The browser pays the same tax (found 2026-12-17)

A fast boot to an unusable page is not a fast start. With the server up on `:8188`, the
**web UI took ~12 minutes and 98 MB to load**: individual `.mjs` files showing **7.3
minutes** each in the network panel, dozens more still pending.

Same root cause, different consumer. ComfyUI serves every custom node's `web/` directory
straight off the `custom_nodes` symlink — off Drive — so the browser pays exactly the cold
per-file latency the Python imports used to.

This was self-inflicted. Web assets were **deliberately excluded** from
`PREWARM_EXTENSIONS`, with the comment "served later, on demand, so warming them buys
nothing for boot". True of boot, and wrong about the product — the metric moved, the
experience didn't. `.js`, `.mjs`, `.css`, `.html`, `.svg`, `.woff`, `.woff2` are now
warmed.

Measured against the four repos available locally, that roughly doubles the file count of
the `custom_nodes` root but adds only ~11 MB, so the warm-up should grow by seconds, not
minutes, against ~12 minutes of browser time.

Images stay out on purpose: they load after the module graph, don't block interactivity,
and node packs carry doc/gallery images that would bloat the warm-up for nothing. The
network panel showed scripts and stylesheets blocking, not images. Revisit only if a
panel says otherwise.

### Where it stands

Remaining: the pre-warm's 286s, now bounded by Drive's sublinear response to concurrency
rather than by anything in this launcher, and Manager's ~70s import if `network_mode` is
ever switched.

## Suggested order

1. **C** — free, if the packs genuinely aren't wanted.
2. **A** — built; one measured cold start says whether it lands near the ~25s warm floor
   or whether Drive throttles the concurrency. If it throttles, raising
   `PREWARM_WORKERS` is the first dial, since the work is latency-bound, not bandwidth-bound.
3. **B** — only if A falls short, since it trades away pack-local persistence.

Re-measure after each with the `⏱ Cold-start breakdown`; `launcher_timings.jsonl` on
Drive keeps the before/after side by side.

## Observed in passing

Colab's network is fast: the warm run pulled a 6.3 MB pinggy wheel at **31.6 MB/s**. The
old Drive-backed `PIP_CACHE` moved ~858 MB at about 3.2 MB/s. That is the measurement
behind moving the pip cache to `/content` — PyPI is roughly ten times quicker than reading
our own cache back off Drive.

## Related fix already landed

The 30-minute readiness deadline fired ~3 minutes before this boot finished, and
`launch_comfy` returned before opening the tunnel — leaving a working server unreachable,
with pressing Launch again answering only "Already running." `ensure_tunnel` is now split
out and attaches a tunnel to an already-running server, and a server that answers right at
the deadline is no longer abandoned.
