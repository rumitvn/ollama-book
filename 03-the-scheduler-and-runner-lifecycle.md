# Chapter 3 — The Scheduler & the Runner Lifecycle ★

> **Goal:** Understand Ollama's central abstraction: **decide what fits where, then keep it alive exactly as
> long as it's wanted.** We dissect `server/sched.go` — the file the whole daemon orbits — in four case
> studies: (A) how it estimates VRAM and picks a GPU with the *80%-fit rule*, (B) how it launches a runner
> and tracks its lifecycle, (C) how it serves parallel and multi-model requests concurrently, and (D) how it
> recovers from an out-of-memory load and evicts idle runners on a `keep_alive` timer. Grounded in
> `ollama/ollama` at **`v0.30.8`** (`12e0437`).
>
> This is the flagship chapter. Take your time; read every cited file.

---

## 3.1 Why it matters

Everything else in Ollama is plumbing around this one file. The CLI is a client; the handlers are adapters;
the runner is a subprocess. The **scheduler** is the part that does the actual hard thinking — the thinking
you used to do by hand on the Hexagon: *given a fixed memory budget and a model of known shape, does it fit?
On which device? If not, what do I evict? And once it's loaded, when do I tear it down to reclaim memory?*

A bundler's hot loop runs once at build time. Ollama's scheduler runs **every request, live, with real
hardware limits**, and it has to be correct under concurrency — two models, parallel requests, a load that
blows past VRAM mid-flight. `sched.go` is 1739 lines because those cases are genuinely hard. This chapter is
long because it's worth it: understand `sched.go` and you understand Ollama.

---

## 3.2 The data model

Two structs carry all the state. First, the `Scheduler` itself (`server/sched.go:61`) — it's mostly
**channels** (the belts from §0.4) and one guarded map:

| Field | Line | Purpose |
|---|---|---|
| `pendingReqCh chan *LlmRequest` | `:62` | inbound queue of requests needing a runner |
| `finishedReqCh chan *LlmRequest` | `:63` | a request's context finished → decrement refcount |
| `expiredCh chan *runnerRef` | `:64` | a runner should be torn down (idle / evicted) |
| `unloadedCh chan any` | `:65` | one runner's unload + VRAM recovery is complete |
| `loadedMu sync.Mutex` | `:68` | guards `loaded` and `activeLoading` |
| `loaded map[string]*runnerRef` | `:75` | every resident runner, keyed by model |
| `loadFn` / `newServerFn` / `getGpuFn` | `:77`–`:79` | indirections (overridable in tests) to `load`, `llm.NewLlamaServer`, GPU discovery |

Second, a `runnerRef` (`server/sched.go:1339`) — one resident model runner and its bookkeeping:

| Field | Line | Purpose |
|---|---|---|
| `refCount uint` | `:1341` | in-flight requests; can't unload while > 0 |
| `llama llm.LlamaServer` | `:1343` | the actual runner process handle |
| `gpus []ml.DeviceID` | `:1346` | which devices it was placed on |
| `vramSize` / `totalSize` | `:1349`–`:1350` | memory footprint (used in recovery math) |
| `sessionDuration time.Duration` | `:1352` | the `keep_alive` window |
| `expireTimer *time.Timer` | `:1353` | fires after `sessionDuration` → pushes `expiredCh` |
| `numParallel int` | `:1359` | parallelism it was launched with |
| `*api.Options` (embedded) | `:1365` | the launch options |

The request that flows through is `LlmRequest` (`server/sched.go:30`): a context, `successCh`/`errCh`
channels, and a set of "auto" flags (`numCtxAuto`, `numBatchAuto`, `oomRetryAttempted`) that drive the OOM
recovery in case study D.

> 🧠 **Mental model:** the scheduler is **one mutex-guarded map of resident runners, plus four channels that
> drive a state machine over it.** Requests come in one channel, finishes and expiries come in two more, and
> the fourth (`unloadedCh`) is the "VRAM is free again, you may proceed" handshake. Everything below is that
> sentence in detail.

The whole thing is driven by two goroutines spawned in `Run` (`server/sched.go:210`): `processPending`
(`:221`) and `processCompleted` (`:363`).

```text
        GetRunner / getRunner (sched.go:131,165)
                     │  already loaded & reusable?
            ┌────────┴────────┐
          yes                 no
            │                  │
   useLoadedRunner       pendingReqCh ───────────────┐
   (refCount++, :471)     (cap = MaxQueue)           ▼
            │                          ┌───────────────────────────────┐
            │                          │ processPending  (goroutine 1)  │
            │                          │   sched.go:221                 │
            │                          │  snapshot loaded/GPUs          │
            │                          │  loadFn → load (:492)          │
            │                          │  needs evict? expiredCh ──┐    │
            │                          │  wait <-unloadedCh ◄──────┼─┐  │
            ▼                          └───────────────────────────┼─┼──┘
     successCh / errCh ◄── delivered by the load goroutine         │ │
                                                                   │ │
   req.ctx.Done() ─go─► finishedReqCh ──┐                          │ │
                                        ▼                          │ │
                       ┌───────────────────────────────────────┐  │ │
                       │ processCompleted (goroutine 2) :363    │  │ │
                       │  finishedReqCh: refCount--; arm timer  │  │ │
   expireTimer ───────►│  expiredCh: waitForVRAMRecovery        │  │ │
   (sessionDuration)   │    → unload → delete(loaded)           │  │ │
                       │    → unloadedCh ───────────────────────┼──┘ │
                       └────────────────────────────────────────┘    │
                          evictAllAndWait (:1598) drains ─────────────┘
```

---

## 3.3 Case study A — VRAM fitting and the 80% rule

The question: *will this model fit, and on which GPU?* It's answered in `load`
(`server/sched.go:492`) before any runner is started. The steps, in order:

**1. Parallelism.** `load` reads `OLLAMA_NUM_PARALLEL` (`server/sched.go:493`), forcing it to 1 for
embeddings and a few unsafe architectures. Parallelism multiplies the context, which multiplies the KV
cache, so it's an input to the memory estimate.

**2. Read the shape, predict the context.** `llm.LoadModel` returns the `*ggml.GGML` `f` (the Chapter 2
metadata). From it, `effectiveLlamaServerContext` (`server/sched.go:794`) computes the real context as
`effectiveModelContext(numCtx, f) * numParallel` — and `effectiveModelContext` (`:145`) clamps your requested
`num_ctx` down to the model's *trained* context (`modelTrainContext`, `:149`, which reads
`f.KV().ContextLength()`). You cannot ask for more context than the model was trained for.

**3. Predict VRAM.** `predicted := llm.PredictServerVRAM(modelPath, f, predictedCtx)`
(`server/sched.go:532`, defined `llm/llama_server.go:2474`). This is weights (≈ file size) + the KV-cache
formula (Chapter 6): `2 × layers × kvHeads × headDim × numCtx × sizeof(dtype)`.

**4. Pick the GPU(s).** `selectLlamaServerPlacement` (`server/sched.go:973`) chooses placement. With ≤1 GPU
or `NumGPU==0` it returns all of them. Otherwise, unless `OLLAMA_SCHED_SPREAD` is set, it tries
`bestSingleGPUFit` (`server/sched.go:1061`) — and here is **the 80% rule** (`server/sched.go:1065`): a model
is only placed on a single GPU if `predictedVRAM ≤ available × 80/100`. The 20% headroom absorbs
fragmentation, the compute buffer, and measurement slop. If no single GPU clears the bar, it falls back to
spreading across a GPU group (`bestGPUGroupByAvailableMemory`, `:1087`).

**5. Account for overhead.** Per-GPU "available" memory isn't the raw free VRAM — it's
`FreeMemory − GpuOverhead() − MinimumMemory()` (`server/sched.go:616`), where `MinimumMemory` is 512 MiB on
Metal, 457 MiB elsewhere (`ml/device.go:359`). The scheduler always reserves a floor.

**6. The fit gate (when other models are loaded).** If you're loading *alongside* a resident model
(`requireFull && len(s.loaded) > 0` and you didn't ask for a partial offload), the scheduler compares
`predicted` against **80% of free memory** again (`server/sched.go:543`–`:557`). Over the line → return
`true`, meaning "evict something to make room" (case study D). Under → "fits alongside," proceed.

> 🧠 **Mental model:** the scheduler never trusts 100% of VRAM. It budgets against **80% of available, minus a
> fixed floor**, computed from GGUF metadata — never from a trial load. This is the same conservative
> headroom you reserved on the DSP so a model that "just fit" on paper didn't OOM the moment the runtime
> allocated its scratch buffers.

> ⚠️ A crucial subtlety for v0.30.8: the scheduler decides *placement and fit*, but it does **not** itself
> choose how many layers to offload. It hands the chosen GPUs to the runner with a `requireFull` flag, and
> `llama-server` auto-detects the layer count (`-ngl auto`). Ollama then reads the realized split back out of
> the runner's logs. Older Ollama had a Go-side `EstimateGPULayers`; it's gone. (More in Chapter 7.)

---

## 3.4 Case study B — launching a runner and its lifecycle

Once `load` decides a model fits, it builds and starts a runner. `GetRunner` (`server/sched.go:131`) is the
public entry; it calls `getRunner` (`:165`), which clamps `NumCtx`, builds the `LlmRequest` with buffered
result channels, and either reuses a loaded runner or enqueues onto `pendingReqCh`.

Inside `load`, under `loadedMu`:

1. **Build the server.** `s.newServerFn(...)` (`server/sched.go:573`) → `llm.NewLlamaServer`
   (`llm/server.go:108`) constructs the runner object (it hasn't started the process yet) and stashes it as
   `s.activeLoading` (`:597`) — only one model loads at a time.
2. **Start it.** After releasing the lock, `gpuIDs, err := llama.Load(...)` (`server/sched.go:627`) actually
   spawns the `llama-server` subprocess and waits for it.
3. **Wrap it in a `runnerRef`.** `server/sched.go:696`–`:716`: capture the `llama` handle, the `gpus`, the
   `sessionDuration`, `totalSize`/`vramSize` from `llama.MemorySize()`, and `pid` from `llama.Pid()`.
4. **Register it.** Insert into the `loaded` map under `loadedMu` (`:728`), clearing `activeLoading`.
5. **Wait until running, asynchronously.** A goroutine (`server/sched.go:732`–`:753`) calls
   `llama.WaitUntilRunning`; on success it sets `refCount++`, `loading=false`, wires a context-done watcher
   that will push the request onto `finishedReqCh`, and finally **delivers the runner on `successCh`** — which
   is what unblocks `scheduleRunner` back in the handler (Chapter 1, step 8). On failure it pushes
   `expiredCh` to tear the half-loaded runner down.

The **reuse** path is much cheaper. `useLoadedRunner` (`server/sched.go:471`): lock, `refCount++`, stop any
pending expire timer, refresh the session duration, deliver the runner, and start the context-done watcher.
No process spawn, no VRAM estimate — this is the "second `ollama run` is instant" path from Chapter 1.

```text
 [PENDING] ── load() ──► [LOADING] ── WaitUntilRunning ok ──► [LOADED] ──► serving (refCount++/--)
   on pendingReqCh        refMu held, in `loaded`               │  reuse: useLoadedRunner refCount++
                              │ WaitUntilRunning err             │  refCount==0 → arm/fire expireTimer
                              ▼                                  ▼
                          (push expiredCh) ───────────────► [EXPIRED] ── waitForVRAMRecovery ──► unload()
                                                                  │           → delete(loaded)
                                                                  ▼           → unloadedCh signal
                                                              [UNLOADED]
```

---

## 3.5 Case study C — concurrency: parallel and multi-model

The scheduler serves three kinds of concurrency at once, and the discipline is "one mutex for the map,
one mutex per runner."

**Parallel requests to one model.** When a request arrives and a suitable runner is already loaded,
`useLoadedRunner` (`server/sched.go:471`) just bumps `refCount` (`:474`) and hands back the *same* runner.
The runner was launched with `numParallel` slots; multiple in-flight requests share it. No new load.

**Multiple models at once.** `processPending` (`server/sched.go:221`) reads `MaxRunners` from
`OLLAMA_MAX_LOADED_MODELS`, defaulting to an automatic cap of `defaultModelsPerGPU × max(gpuCount, 1)` —
where `defaultModelsPerGPU = 3` (`server/sched.go:87`). Each model is a distinct key in the `loaded` map.
The scheduling loop (`:239`) snapshots the map under `loadedMu` and branches three ways:

- a suitable runner exists → reuse/reload it;
- at the runner cap → `findRunnerToUnload` (`:261`) picks a victim;
- room remains → compute the GPU situation and `loadFn(...)` a new one.

**First vs additional model.** The very first model loads with `requireFull=false` (`server/sched.go:296`) —
it's allowed to spill to system RAM if it must. Each *additional* model loads with `requireFull=true`
(`:306`): if it doesn't fully fit alongside the residents, `load` returns `true` and the loop evicts.

**The locking discipline.** `loadedMu` guards every read/write of `loaded` and `activeLoading`; each
runner's own `refMu` guards its `refCount` and timers. That two-level locking is why a finishing request
(touching one runner's `refMu`) never blocks the scheduler from placing a different model (touching
`loadedMu`).

> 🧠 **Mental model:** **parallelism within a model is a refcount; concurrency across models is a map with a
> cap.** A request either increments a counter on an existing runner or claims a slot in the map (possibly
> evicting). Two locks keep those two axes independent.

---

## 3.6 Case study D — OOM recovery and keep-alive eviction

This is the subtlest part, and the most "edge." Two pressures: a load that's too big, and a runner that's
been idle too long.

**Keep-alive eviction.** When a request finishes, `processCompleted` decrements `refCount`
(`server/sched.go:380`). If it hits zero, it consults `sessionDuration` (from your `keep_alive`, or
`OLLAMA_KEEP_ALIVE`): if ≤ 0, expire immediately; otherwise arm `time.AfterFunc(sessionDuration, …)`
(`:391`) that will push the runner onto `expiredCh` when it fires. On the expiry, the runner is unloaded and
deleted from the map (`:410`–`:463`). That timer is why `ollama ps` shows an `until` a few minutes out, and
why an idle model quietly disappears — exactly what you watched in Lab 1.

**VRAM recovery wait.** Unloading isn't instant — freeing GPU memory is asynchronous. So after `unload`,
`waitForVRAMRecovery` (`server/sched.go:1449`) **polls** the device every 250 ms until ~75% of the runner's
`vramSize` has actually been reclaimed (or a 5 s timeout). Only then does it signal `unloadedCh`, letting the
blocked `processPending` proceed to load the new model into space that's genuinely free. (It skips the wait
for CPU/Metal/integrated, where the accounting model differs.)

**OOM on load → shrink the context.** If a load fails with out-of-memory and the context was auto-derived,
`reduceAutoNumCtxForLoadOOM` (`server/sched.go:758`) steps `num_ctx` down (32768 → 4096 → give up via
`nextLowerAutoNumCtx`), recomputes the batch, and returns `ok=true` so `load` retries with a smaller
footprint. The `oomRetryAttempted` flag prevents an infinite loop.

**OOM with other models loaded → evict everything else.** If the OOM happens while *other* models are
resident, the scheduler instead calls `evictAllAndWait` (`server/sched.go:1598`), which expires every runner
except the one being loaded and drains one `unloadedCh` per evicted runner — clearing the board so the new
model gets a clean shot.

**Runtime OOM (during inference).** If a *running* model OOMs mid-generation,
`expireRunnersForRuntimeOOM` (`server/sched.go:1640`) expires all loaded runners to free memory before the
next request retries.

> 🧠 **Mental model:** the scheduler treats OOM as a **negotiation, not a crash.** First try a smaller
> context; if that's not the problem, evict the other tenants; if it's a live model, free everyone and
> retry. And it never assumes freed VRAM is instantly available — it *waits and verifies* before reusing it.
> That "free, then poll until actually free" loop is the single most edge-flavored piece of code in Ollama.

---

## 3.7 Lab 3 — watch fit, eviction, and keep-alive

With your daemon running, drive the scheduler through its decisions and read them in the logs.

```bash
# 1. turn on debug logging and (re)start the daemon
OLLAMA_DEBUG=1 ollama serve     # watch this terminal

# 2. in another terminal: load a model with a SHORT keep-alive, then watch it expire
curl -s http://localhost:11434/api/generate \
  -d '{"model":"llama3.2","prompt":"hi","keep_alive":"15s"}' >/dev/null
ollama ps                        # note the "until" ~15s out
sleep 20 && ollama ps            # gone — keep-alive eviction

# 3. force a fit/eviction decision: load two models, watch the second's placement
ollama run llama3.2 "one" >/dev/null
ollama run qwen2.5 "two"  >/dev/null
ollama ps                        # how many are co-resident?
```

> 🧪 **Record in `labs/lab3-scheduler.md`:** (a) the `ollama ps` `until` value vs your `keep_alive`; (b) the
> debug log lines around the VRAM estimate and GPU placement for the second model (grep the `serve` output
> for `memory`, `offload`, `available`, `evict`); (c) whether both models stayed loaded or one was evicted.
> **Expected:** `keep_alive:"15s"` yields an `until` ~15 s out and the runner is gone after the timer fires;
> loading the second model logs a VRAM prediction and a placement decision, and either co-loads (fit) or
> evicts the first (didn't fit under the 80% rule). You've just watched §3.3 and §3.6 happen on your own
> hardware.

---

## 3.8 Checkpoint

1. State the scheduler's data model from memory: what's in the `Scheduler` struct, and what's in a
   `runnerRef`? Which two goroutines drive everything?
2. Walk the VRAM-fit decision in `load`: where does the predicted size come from, and what *exactly* is the
   80% rule comparing against?
3. Distinguish the load path from the reuse path. Which one spawns a process, and which one just increments
   a counter — and which file:line is each?
4. How does the scheduler serve parallel requests to one model vs concurrent requests to different models?
   Name the two locks and what each protects.
5. Describe the three OOM responses (auto-ctx shrink, evict-others, runtime-OOM). When is each used?
6. Why does `waitForVRAMRecovery` exist — what bug would you get without it?

> If #2 is shaky, re-read §3.3 — the 80% rule and the GGUF-derived estimate are the heart of the chapter. If
> #6 is shaky, re-read §3.6; the "free, then poll until free" loop is the subtlety Chapters 6–7 build on.

---

## 🔌 Connect to your past (QCS605 / Hexagon DSP)

This chapter *is* your old job, written down. On the QCS605 you were the scheduler: you computed a model's
memory footprint from its shape before committing it, you reserved headroom because the runtime's scratch
allocations would eat into "free" memory, you decided which compute island it landed on, and — when a new
model needed to come in — you evicted a resident one and *waited for the DMA to actually finish* before
reusing the buffer. Every one of those moves has a named function here: `PredictServerVRAM` is your
footprint calculation, the 80% rule in `bestSingleGPUFit` is your headroom reserve, `selectLlamaServerPlacement`
is your island assignment, `findRunnerToUnload` + `waitForVRAMRecovery` is your evict-and-wait. The OOM
negotiation in §3.6 is the graceful-degradation path you wished you'd had instead of a hard fault. The one
honest difference is the offload count: you hand-tuned how many layers went to the accelerator; Ollama
delegates that to `llama-server`'s auto-detect and reads the result back. Hold that thread — it's the bridge
into the next chapter, where we cross the boundary into the runner the scheduler has been launching all along.

**Next:** [Chapter 4 — The Runner & the Streaming Completion Loop →](04-the-runner-and-completion-loop.md)
