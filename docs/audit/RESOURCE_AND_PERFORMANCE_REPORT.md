# Resource and Performance Report

Phase K deliverable. Measurements taken on the audit host on 2026-12-07. Only short synthetic workloads
were run; no stress test was performed.

---

## 1. Host measured

| Resource | Value |
|---|---|
| OS | Windows 10 (10.0.19045) |
| CPU | **Intel Core i5-3320M @ 2.60 GHz — 2 physical cores / 4 logical processors** (`Win32_Processor`: `NumberOfCores=2`, `NumberOfLogicalProcessors=4`) |
| RAM | **8.5 GB total, 3.0 GB free** at measurement |
| Disk (project drive `F:`) | **149.5 GB total, 26.6 GB free** |
| GPU | **None** — `nvidia-smi` not found |
| FFmpeg | 9.0.2 essentials build (gyan.dev), with `libx264`, `libx265`, `nvenc`, `qsv`, `amf`, `libvpx`, `libaom`, `libass`, `freetype`, `fontconfig` compiled in |
| FFprobe | 9.0.2 |
| Python | **3.14.8** (project pins are compatible; all wheels resolved, including `sherpa_onnx 2.0.1` cp314) |
| Node | 22.16.0 (no `node_modules` installed) |
| Docker | 29.8.2 present; no image built during this audit |

## 2. Measured workload

### 2.1 Vertical render

Synthetic 1920×1080 @30 fps, 30 s source → 1080×1920 crop/scale, `libx264 -preset veryfast -crf 23`:

- **17.7 s wall time for 30 s of output = ~1.7× realtime**, single process, **2 physical cores (4 logical processors)**.
- Output verified with FFprobe: **1080×1920 H.264**.

This is representative of the cheap end of the product: `render.render_clip` adds ASS caption burn-in,
Pillow-drawn boxes and sometimes facecam compositing, so real clips cost more than this number.

### 2.2 Probe/ingest overhead

FFprobe on short files is sub-second. Audio extraction for transcription is a second full decode pass
(`media.extract_audio`), which on this host is roughly realtime for 1080p.

### 2.3 Speech model and ASR

Not benchmarked: the English model is ~480 MB and requires a download; the Arabic model ~107 MB. No
inference was run (see `VIDEO_PIPELINE_AUDIT.md` V2, BLOCKED).

## 3. Implied capacity on this machine

| Workload | Estimate | Basis |
|---|---|---|
| One 60 s clip render | ~35 s | measured 1.7× realtime + caption burn-in overhead |
| One 10-minute video → 6 clips | ~3.5–5 min render + transcription + AI time | render math + pipeline stages |
| Concurrent video jobs | **1 render at a time** (a second only if it is audio/API work) | the host has **2 physical cores**; `JOB_WORKERS` defaults to `max(2, cpu_count)` = 4, which is 2× the physical core count and will thrash |
| Concurrent live recordings | **1** on this host (2 at most) | each recording is an ffmpeg process plus buffer writes; `MAX_LIVE_TOTAL` default would allow 8, far beyond this CPU |
| AI agents (LangGraph/Hermes) | **1 lightweight process** alongside 1 render | agents are I/O-bound but need RAM |
| Postiz-style scheduling stack (Node + Postgres + Redis + Temporal) | **Not advisable here** | 2 vCPU/2 GB is Postiz's stated floor, and this host has 3 GB free with renders running |

**Disk is the binding constraint.** 26.6 GB free is roughly:
- 480 MB English speech model + 107 MB Arabic,
- a handful of long videos (a 2-hour 1080p recording can be 2–6 GB),
- clip outputs and thumbnails.

There is no limit by default (`PEAKCUT_MAX_USER_GB` unlimited), so an autonomous agent could fill the
drive before anyone notices. `load.py` refuses new work below `MIN_FREE_DISK_GB`, which is the only
guard.

## 4. Configuration defaults that matter for agents

| Setting | Default | Consequence |
|---|---|---|
| `PEAKCUT_JOB_WORKERS` | `max(2, cpu_count)` = 4 here | 4 workers on 2 physical cores; set **2** |
| `PEAKCUT_MAX_LIVE` | `max(8, 2*cpu)` = 8 | Unsafe on this host; set **1** |
| `PEAKCUT_LIVE_RENDER_WORKERS` | `max(2, min(4, cpu//4))` = 2 | Reasonable |
| `PEAKCUT_MAX_ACTIVE_JOBS_PER_USER` | unlimited | An agent loop needs its own cap; set 3 when agents exist |
| `PEAKCUT_MAX_USER_GB` | unlimited (sentinel `10**7`) | **Do not set a fixed 40 GB on a 26.6 GB-free disk.** Phase 1 replaces this with a dynamic budget (P1.6) |
| `PEAKCUT_STORAGE_RESERVE_GB` | does not exist yet | Phase 1 adds it, default **15** |
| `PEAKCUT_KEEP_SOURCE` | 1 (keep) | Sources accumulate; `PEAKCUT_TIDY=1` trims |
| `PEAKCUT_MAX_VIDEO_HOURS` | unlimited | A very long video can occupy the machine for hours |

## 5. Recommendations

1. **Cap concurrency for the agentic phase**: `PEAKCUT_JOB_WORKERS=2`, `PEAKCUT_MAX_LIVE=1`,
   `PEAKCUT_MAX_ACTIVE_JOBS_PER_USER=3`. On this host the effective storage allowance is **dynamic**
   (≈11.6 GB = 26.6 GB free − 15 GB reserve), never a fixed 40 GB (P1.6).
2. **Do not co-locate Postiz** (or any Node/Postgres/Redis/Temporal stack) with rendering on this
   machine. Use the existing in-app publisher.
3. **Stage Google Drive as cold storage**, not as a mounted working disk: download → process locally →
   upload → delete local source (see `GOOGLE_DRIVE_INTEGRATION_REPORT.md`).
4. **Pin Python 3.11–3.13** for production parity with the Docker image (`python:3.11-slim`), even though
   3.14 works here after adding `yt-dlp`, `tzdata` and `sherpa-onnx`.
5. **Add a disk-headroom alarm** to the agent supervisor: refuse new jobs under 15 GB free; the current
   `load.MIN_FREE_DISK_GB` check protects the renderer, not the agent's own uploads.
