# Chapter 7 — Hardware Discovery & GPU/Accelerator Offload

> **Goal:** Reach the metal. Understand how Ollama discovers your accelerators — CUDA, ROCm, Metal, Vulkan —
> reads their free VRAM, special-cases **Jetson/Tegra and integrated GPUs**, and turns all of that into the
> placement decision the scheduler made in Chapter 3. This is the chapter your QCS605/Hexagon past was made
> for. Grounded in `ollama/ollama` at **`v0.30.8`** (`12e0437`).

---

## 7.1 Why it matters

Every memory decision in this book assumed a fact the daemon has to *discover*: how much VRAM is free, on
how many devices, of what kind. That discovery is genuinely hard — there are four GPU APIs, drivers lie,
integrated GPUs share system RAM, and embedded boards like the Jetson have their own rules. This chapter is
where Ollama figures out what hardware it's actually running on, and it's the most direct line to your edge
background: deciding what runs on the accelerator vs the host, under a fixed memory budget, on heterogeneous
silicon, is *literally* the job you did on the QCS605.

---

## 7.2 Discovery is itself a subprocess probe

Here's the architectural twist that ties back to Chapter 4: Ollama doesn't enumerate GPUs with in-process
cgo. It **spawns a runner and asks it.** `GPUDevices` (`discover/runner.go:36`) bootstraps by globbing the
per-accelerator runner libraries, launching a `llama-server` per library, and hitting its `/info` endpoint to
get back a list of `DeviceInfo`. The same subprocess-boundary discipline from Chapter 4 is reused for
hardware discovery — the runner that knows how to talk to CUDA is the authority on what CUDA devices exist.

The device record is `DeviceInfo` (`ml/device.go:277`). The fields that drive every decision:

| Field | Line | Meaning |
|---|---|---|
| `Integrated bool` | `:292` | shares system RAM (iGPU) vs discrete VRAM |
| `TotalMemory uint64` | `:299` | the device's total memory |
| `FreeMemory uint64` | `:302` | what's actually available right now |
| `GFXTarget` | `:322` | AMD gfx string (e.g. `gfx1151`) |
| `Library` (via `DeviceID`) | — | which backend: CUDA / ROCm / Metal / Vulkan |

> 🧠 **Mental model:** discovery is "spawn the expert, ask it, cache the answer." Each accelerator's runner
> library is the only thing that truly knows that accelerator's free memory, so Ollama asks *it* over the
> same HTTP boundary it uses for inference. Free memory is then refreshed from live runners as models load
> and unload.

---

## 7.3 The four libraries, and how drivers lie

Each GPU API needs its own handling, and most of `discover/` is the accumulated scar tissue of "the driver
reported something we can't trust":

- **CUDA** — `filterOldCUDADriver` (`discover/cuda_compat.go:10`) drops devices whose compute capability is
  too old for the installed driver (compute < 7 needs driver ≥ 570).
- **ROCm** — `discover/amd.go` parses gfx targets from stderr, honors `HSA_OVERRIDE_GFX_VERSION`, gates on
  whether rocBLAS actually ships kernels for that gfx, and on Linux reads KFD/sysfs to tell integrated from
  discrete.
- **Metal** — `discover/gpu_darwin.go` + a cgo `.m` file read `recommendedMaxWorkingSetSize` and the Mach
  `vm_statistics64` for free memory. On Apple Silicon, "VRAM" *is* system RAM (unified memory).
- **Vulkan** — `discover/vulkan.go` detects unified-memory (UMA) devices from the runner's
  `ggml_vulkan: … uma: 0/1` log line.

The reserved floor from Chapter 3 lives here too: `MinimumMemory()` (`ml/device.go:359`) returns 512 MiB on
Metal, 457 MiB elsewhere — memory Ollama refuses to count as available, because the runtime will need it for
buffers the moment it loads.

---

## 7.4 The embedded path: Jetson, Tegra, and integrated GPUs

This is the section closest to home. Ollama has first-class handling for exactly the kind of unified-memory,
integrated, embedded silicon you worked on.

**Jetson / Tegra.** `CudaTegra` (`discover/gpu.go:18`) reads the `JETSON_JETPACK` environment variable, and
`cudaJetpack()` (`discover/gpu.go:40`) maps the L4T release to a JetPack runner variant — L4T 35 → jetpack5,
L4T 36 → jetpack6 — reading `/etc/nv_tegra_release` to detect it. The bootstrap then picks the matching
`cuda_jetpack*` runner library and skips the others. The comment in the source even names the motivation:
*reducing Ollama-allocated overhead on L4T/Jetson devices.* On an embedded board, every reserved megabyte
matters — a fact you don't need explained.

**Integrated GPUs.** `filterIntegratedGPUs` (`discover/runner.go:373`) drops iGPUs by default unless they're
on an allow-list (Apple Silicon always kept; specific ROCm targets like `gfx1151` — the Radeon 8060S in the
Ryzen AI Max+ — allowed) or `OLLAMA_IGPU_ENABLE` is set. The ROCm integrated-detection heuristic
(`discover/amd.go:370`) is a beautiful piece of edge pragmatism: a device with **≤ 4 GiB VRAM but ≥ 8 GiB
shared GTT, and GTT ≥ 4× VRAM**, is treated as integrated.

**Unified-memory accounting.** For integrated GPUs, "GPU free memory" is a misleading baseline because the
GPU and CPU share one pool. So `availableMemoryForLoad` (`server/sched.go:929`) takes the *minimum* of system
free RAM and the shared-GPU free, and adds that to true discrete VRAM — so an iGPU is budgeted against actual
shared availability, not a fictional dedicated number. And placement *prefers discrete over integrated* on a
tie (`betterPlacementGPU`), because a discrete card's VRAM is genuinely private.

> ⚠️ If you run Ollama on a Jetson or a unified-memory laptop and inference falls back to CPU, this is the
> code to read. The iGPU was probably filtered out by `filterIntegratedGPUs`, or its shared memory was
> budgeted conservatively by `availableMemoryForLoad`. Both are deliberate, and both have overrides.

---

## 7.5 The offload decision, end to end

Now assemble Chapters 3 and 7 into one picture. The offload decision at `v0.30.8` is **split** between Go
(which device, does it fit) and the runner (how many layers, realized):

**Go side — placement and fit (pre-spawn):**

1. `selectLlamaServerPlacement` (`server/sched.go:973`) chooses the device(s).
2. `bestSingleGPUFit` (`server/sched.go:1061`) applies the 80% rule: a GPU is chosen only if
   `predictedVRAM ≤ available × 80/100` (`server/sched.go:1065`).
3. Per-device available = `FreeMemory − GpuOverhead() − MinimumMemory()` (`server/sched.go:616`).
4. **Partial offload** is detected by `explicitPartialGPUOffload` (`server/sched.go:786`): true only when you
   set `NumGPU` to fewer layers than the model has. When set, the full-fit gate is skipped so a deliberate
   spill to CPU proceeds.

**Runner side — realized layers (post-spawn):**

5. The daemon passes the chosen GPUs and a minimal argv, letting `llama-server` **auto-detect** `-ngl`.
6. Ollama then parses the *actual* split back out of the runner's logs:
   `offloadedLayersRegex` (`llm/llama_server.go:2535`) matches `offloaded N/M layers to GPU`. If the model
   couldn't fully offload, that surfaces as `ErrLoadRequiredFull` (Chapter 3/4).

```text
discover (runner.go:36)  ── spawn llama-server per lib ─► GET /info ─► []DeviceInfo
   filterIntegratedGPUs / Jetson cudaJetpack / filter old drivers
        │  FreeMemory, Integrated, GFXTarget …
        ▼
scheduler.load (sched.go:492)
   predicted = weights + KVcache          (Ch 6 formula)
   selectLlamaServerPlacement ─► bestSingleGPUFit:  predicted ≤ avail × 0.80 ?  (prefers discrete)
   avail = FreeMemory − GpuOverhead − MinimumMemory(512/457 MiB)
        │  (skip full-fit gate if explicitPartialGPUOffload)
        ▼
   llama.Load ─► spawn with -ngl auto ─► llama-server picks layer count from free VRAM
        ▼
   parse "offloaded N/M layers to GPU"  ─► realized split   (llama_server.go:2535)
```

> 🧠 **Mental model:** Ollama owns *which device and whether it fits*; the runner owns *how many layers land
> there*. That division is newer than most tutorials — older Ollama computed layers in Go (`EstimateGPULayers`,
> now gone). Always check, on a new tag, which side owns the layer count.

---

## 7.6 Lab 7 — read your hardware through Ollama's eyes

See exactly what Ollama discovered and how it placed your model.

```bash
# 1. what did discovery find? (debug log at daemon start)
OLLAMA_DEBUG=1 ollama serve     # grep the startup for: "inference compute", library, total/free memory

# 2. the realized offload split for a load
ollama run llama3.2 "hi" >/dev/null
ollama ps        # the "PROCESSOR" column: 100% GPU, or a GPU/CPU split?

# 3. force a partial offload and watch the split change
curl -s http://localhost:11434/api/generate \
  -d '{"model":"llama3.2","prompt":"hi","options":{"num_gpu":8},"keep_alive":"2m"}' >/dev/null
ollama ps        # now a GPU/CPU split — you asked for only 8 layers on GPU
```

> 🧪 **Record in `labs/lab7-hardware.md`:** from the debug log, your device's library (CUDA/ROCm/Metal/Vulkan),
> total and free memory, and whether it's flagged integrated; from `ollama ps`, the PROCESSOR split at default
> vs `num_gpu:8`. **Expected:** the startup log enumerates your accelerator with its free VRAM (and on a
> Jetson/iGPU, the integrated handling from §7.4 fires); at default the model is fully on GPU (or spills if it
> doesn't fit the 80% rule), and `num_gpu:8` forces an explicit partial offload — a GPU/CPU split you chose,
> via `explicitPartialGPUOffload`. You've now watched §7.5 decide placement on your own silicon.

---

## 7.7 Checkpoint

1. How does Ollama enumerate GPUs — in-process, or by some other mechanism? What does it ask, and of whom?
2. Name the four GPU libraries and one trust problem each handles.
3. What is `MinimumMemory`, and why does the scheduler subtract it before applying the 80% rule?
4. Walk the Jetson path: which env var and which function select the runner variant, and why does it matter
   on an embedded board?
5. How is an integrated GPU's available memory computed differently from a discrete card's, and why?
6. At `v0.30.8`, who decides the GPU *layer count* — Go or the runner — and how does the daemon learn the
   realized split?

> If #5 is shaky, re-read §7.4 — unified-memory accounting is the crux of edge deployment and the thing most
> often misread. If #6 is shaky, re-read §7.5; the Go/runner split is the modern offload story.

---

## 🔌 Connect to your past (QCS605 / Hexagon DSP)

This chapter is your day job, full stop. On the QCS605 you had heterogeneous compute — CPU, GPU, DSP — with
*unified memory* shared across all of it, and your hardest decisions were exactly the ones in §7.4–§7.5: is
this an integrated device where "GPU memory" is really system memory I'm also using for everything else? How
much headroom must I reserve before the runtime's own allocations OOM me? How many layers can I actually push
to the accelerator before I spill? Ollama's `availableMemoryForLoad` taking `min(systemFree, sharedGPUFree)`
is precisely the unified-memory accounting you did by hand so the DSP and the host didn't fight over the same
pool. Its `MinimumMemory` floor is your reserved scratch. Its Jetson handling — reading `/etc/nv_tegra_release`
to cut overhead on L4T — is the embedded-target tuning you wrote board-support packages for. And the offload
split is your old layer-assignment problem, now negotiated between a Go control plane and a runner that
auto-detects. You will read this directory faster than anyone, because you've debugged every failure mode in
it on real silicon. The last chapter steps back out to the edges of the system — the API surface — and shows
you how to keep this whole map current as Ollama races forward.

**Next:** [Chapter 8 — Capstone: The API Surface & Staying Current →](08-capstone-api-and-staying-current.md)
