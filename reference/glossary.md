# Glossary & Source Index

> Terms grouped by category, then a **Key files** index mapping the most important symbols to `file:line`
> in the pinned clone. Grounded in `ollama/ollama` at **`v0.30.8`** (`12e0437`). Verify any citation with
> `sed -n "<n>p" <file>` from inside `../ollama`.

---

## Architecture & process model

| Term | Meaning |
|---|---|
| **Daemon** | The long-running `ollama serve` process: the gin HTTP server + the scheduler. Layers 3–5 of the §1.2 model. |
| **CLI / client** | `ollama run`, `ollama pull`, etc. — an HTTP client of the daemon (often the same binary, different process). |
| **Runner** | The `llama-server` C/C++ subprocess that actually runs inference. Spawned by the daemon, driven over HTTP/SSE. Layer 6. |
| **Scheduler** | `server/sched.go` — decides which model loads on which device, evicts to make room, and unloads idle runners. The flagship. |
| **Process boundary** | Where one process ends and another begins. Ollama has two: CLI↔daemon (HTTP :11434) and daemon↔runner (HTTP, private port). |
| **`llama-server`** | The vendored llama.cpp built as a standalone C/C++ binary (`ollama-llama-server`), pinned via `LLAMA_CPP_VERSION` (`b9509`). |

## Model artifact

| Term | Meaning |
|---|---|
| **Modelfile** | The recipe (`FROM`, `PARAMETER`, `TEMPLATE`, `SYSTEM`, …) parsed into `[]Command`. |
| **Manifest** | An OCI/Docker v2 JSON document listing a config blob + layer blobs by digest. One per model:tag. |
| **Blob** | A content-addressed file under `blobs/sha256-…`, named by the hash of its own contents (so identical content is stored once). |
| **Layer** | A typed reference to one blob (`…image.model`, `…image.template`, `…image.system`, …). |
| **GGUF** | The weights container: magic + KV metadata + tensor table + tensor data. Read by the pure-Go `fs/ggml`. |
| **KV (metadata)** | GGUF key/value metadata (`block_count`, `embedding_length`, `attention.head_count_kv`, …) — read to size a model without loading it. |

## Scheduling & memory

| Term | Meaning |
|---|---|
| **`runnerRef`** | One resident runner + its bookkeeping (refcount, GPUs, keep-alive timer, footprint). |
| **refCount** | In-flight requests against a runner; it cannot unload while > 0. Parallelism within a model is a refcount. |
| **The 80% rule** | A model is placed on a GPU only if `predictedVRAM ≤ available × 80/100` — 20% headroom for buffers/fragmentation. |
| **`keep_alive`** | How long an idle runner stays loaded before a timer evicts it. Per-request or `OLLAMA_KEEP_ALIVE`. |
| **Eviction** | Unloading a resident runner to free VRAM for another. Picks a victim, unloads, and *waits for VRAM recovery*. |
| **VRAM recovery wait** | Polling the device until freed memory is actually reclaimed before reusing it (`waitForVRAMRecovery`). |
| **OOM reduction** | On an out-of-memory load, auto-shrinking `num_ctx`/`num_batch` and retrying (`reduceAutoNumCtxForLoadOOM`). |
| **`requireFull`** | Whether a model must fit fully in VRAM. The first model may spill (false); additional models must fit (true) or evict. |

## Inference & runtime

| Term | Meaning |
|---|---|
| **`LlamaServer`** | The interface (`llm/server.go:59`) between the daemon and a runner. `Completion` is the token-generation boundary. |
| **SSE** | Server-sent events — the line-by-line `data: {…}` stream the runner emits and the daemon consumes per token. |
| **KV cache** | Per-layer store of past tokens' keys/values, making generation linear instead of quadratic. Size = `2 × layers × kv_heads × head_dim × ctx × 2`. |
| **Causal cache** | The default KV cache (`kvcache/causal.go`); keeps all tokens, masks future positions. |
| **Sliding-window (SWA)** | A KV cache that keeps only the last *window* tokens — flat memory as context grows. |
| **Recurrent cache** | Fixed-size conv + recurrent state for Mamba/RWKV models — constant memory regardless of context. |
| **Native Go engine** | `ml/` + `model/` — an in-process inference engine, fully built but **dormant** at this tag (`NewBackend` returns "unsupported backend"). |
| **`Backend` / `Tensor`** | The native engine's interfaces (`ml/backend.go`): the in-process analog of the `LlamaServer` boundary. |

## Hardware

| Term | Meaning |
|---|---|
| **Library** | Which GPU backend a device uses: CUDA, ROCm, Metal, or Vulkan. |
| **Integrated GPU (iGPU)** | A GPU sharing system RAM. Budgeted against `min(systemFree, sharedGPUFree)`; filtered out by default unless allow-listed. |
| **Jetson / Tegra (L4T)** | NVIDIA embedded boards; Ollama detects them (`JETSON_JETPACK`, `/etc/nv_tegra_release`) and picks a `cuda_jetpack*` runner. |
| **`MinimumMemory`** | A reserved per-device floor (512 MiB Metal, 457 MiB else) never counted as available. |
| **Offload** | Placing model layers on the GPU. At this tag: Go picks the device + fit; `llama-server` auto-detects the layer count. |

## API surface

| Term | Meaning |
|---|---|
| **`Options` vs `Runner`** | `Options` = predict-time knobs (temperature, top_p) forwarded per request; `Runner` = load-time knobs (num_ctx, num_gpu) baked in at load (changing them forces a reload). |
| **OpenAI compat** | `/v1/*` routes — native handlers with a translation **middleware** in front. No separate server. |
| **Template** | A Go `text/template` (from the GGUF chat template) rendering messages + tools + system into the model's prompt string. |

---

## Key files — source index

The symbols worth knowing, by file and line. All verified at `v0.30.8`.

| Symbol | file:line | Role |
|---|---|---|
| `main` | `main.go:11` | Process entry; builds + runs the cobra command tree |
| `RunHandler` | `cmd/cmd.go:712` | `ollama run` — builds options, branches to generate |
| `Client.stream` | `api/client.go:170` | POST + scan the NDJSON response line by line |
| `GenerateRequest` / `ChatRequest` | `api/types.go:62` / `:147` | Top-level request shapes |
| `Options` / `Runner` | `api/types.go:582` / `:602` | Predict-time vs load-time knobs |
| `GenerateRoutes` | `server/routes.go:1794` | The full route table (`/api/*` + `/v1/*`) |
| `GenerateHandler` | `server/routes.go:256` | `/api/generate` handler |
| `ChatHandler` | `server/routes.go:2422` | `/api/chat` (also serves `/v1/chat/completions`) |
| `scheduleRunner` | `server/routes.go:205` | Load model + ask the scheduler for a runner |
| **`Scheduler`** | **`server/sched.go:61`** | The scheduler core (channels + loaded map) |
| **`Scheduler.load`** | **`server/sched.go:492`** | Estimate VRAM, place, evict — the offload decision |
| `getRunner` | `server/sched.go:165` | Build request, fast-path reuse or enqueue |
| `processPending` / `processCompleted` | `server/sched.go:221` / `:363` | The two driving goroutines |
| `useLoadedRunner` | `server/sched.go:471` | RefCount++ and reuse an existing runner |
| `bestSingleGPUFit` | `server/sched.go:1061` | Single-GPU fit (the 80% rule, `:1065`) |
| `explicitPartialGPUOffload` | `server/sched.go:786` | Detect a user-forced partial offload |
| `reduceAutoNumCtxForLoadOOM` | `server/sched.go:758` | Shrink context on a load OOM |
| `waitForVRAMRecovery` | `server/sched.go:1449` | Poll until freed VRAM is actually available |
| `runnerRef` | `server/sched.go:1339` | One resident runner + bookkeeping |
| `LlamaServer` | `llm/server.go:59` | The daemon↔runner interface |
| `NewLlamaServer` | `llm/server.go:108` | Factory for the subprocess-client runner |
| `startLlamaServer` | `llm/llama_server.go:315` | Find binary, pick port, `exec.Command` |
| `FindLlamaServer` | `llm/llama_server.go:306` | Locate the per-accelerator `llama-server-*` binary |
| `llamaServerRunner.Completion` | `llm/llama_server.go:1364` | POST `/completion`, stream SSE → callback |
| `PredictServerVRAM` | `llm/llama_server.go:2474` | Pre-spawn VRAM estimate (weights + KV) |
| `offloadedLayersRegex` | `llm/llama_server.go:2535` | Parse realized `offloaded N/M layers to GPU` |
| `Backend` / `Context` / `Tensor` | `ml/backend.go:16` / `:94` / `:130` | Native Go engine interfaces |
| `NewBackend` | `ml/backend.go:86` | Returns "unsupported backend" — engine dormant |
| `model.New` / `populateFields` | `model/model.go:118` / `:180` | Reflection-driven tensor binding |
| `laguna.Model.Forward` | `model/models/laguna/model.go:412` | A concrete forward pass in Go |
| `Cache` (interface) | `kvcache/cache.go:15` | The KV-cache contract |
| `Causal` / `Causal.Init` | `kvcache/causal.go:20` / `:130` | Default KV cache + sizing |
| `Causal.buildMask` | `kvcache/causal.go:362` | Causal / SWA / chunk masking rules |
| `GPUDevices` | `discover/runner.go:36` | Enumerate accelerators (via runner probe) |
| `DeviceInfo` | `ml/device.go:277` | Per-device VRAM + integrated flag + gfx |
| `MinimumMemory` | `ml/device.go:359` | Reserved floor (512/457 MiB) |
| `cudaJetpack` | `discover/gpu.go:40` | Jetson/L4T → jetpack runner variant |
| `filterIntegratedGPUs` | `discover/runner.go:373` | Drop iGPUs unless allow-listed |
| `GGML.Decode` | `fs/ggml/ggml.go:573` | Eager GGUF decode |
| `KV.BlockCount` / `HeadCountKV` | `fs/ggml/ggml.go:56` / `:93` | GGUF metadata accessors |
| `Manifest` / `NewLayer` | `manifest/manifest.go:16` / `manifest/layer.go:26` | Manifest envelope + content-addressed blob writer |
| `GetModel` | `server/images.go:622` | Hydrate a `Model` from manifest + blobs |
| `createModel` | `server/create.go:691` | Assemble layers + write a manifest |
| `chatPrompt` | `server/prompt.go:23` | Messages → prompt (truncate + render) |
| `Template.Execute` | `template/template.go:257` | Render messages/tools/system into the prompt |
| `ChatMiddleware` | `middleware/openai.go:408` | OpenAI `/v1/chat/completions` adapter |
| `FromChatRequest` / `ToChatCompletion` | `openai/openai.go:482` / `:262` | OpenAI ⇄ Ollama converters |

---

*A RumitX publication · [rumitx.com](https://rumitx.com) · grounded in `ollama/ollama` @ `v0.30.8`*
