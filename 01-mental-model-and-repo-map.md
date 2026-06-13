# Chapter 1 — Mental Model & Repo Map

> **Goal:** Build the one mental model the rest of the book hangs on — **Ollama is a single binary that wears
> two hats (client and daemon), and the daemon is a scheduler in front of a model runtime** — then trace one
> real `ollama run llama3 "hi"` end-to-end, naming every hop by `file:line`, from your keystroke to the
> tokens on screen. Grounded in `ollama/ollama` at **`v0.30.8`** (`12e0437`).

---

## 1.1 Why it matters

Most Ollama confusion comes from not knowing *which process* is doing a thing. "Why did my model reload?"
"Why is it using system RAM and not the GPU?" "Why did the second `ollama run` start instantly?" Every one
of those questions is answerable the moment you hold the right map: where the CLI ends and the daemon
begins, where the daemon ends and the runner begins, and which layer owns each decision. This chapter draws
that map and then drives one request across it so the boundaries are concrete, not abstract.

---

## 1.2 The layer model

From the top, Ollama is six layers. A request falls down them and a stream climbs back up:

```text
┌─────────────────────────────────────────────────────────────────────┐
│ 1. CLI            cmd/    `ollama run` — a cobra command              │
│                   (also an API client; auto-starts the daemon)       │
├─────────────────────────────────────────────────────────────────────┤
│ 2. API client     api/    HTTP + NDJSON streaming over :11434        │
│  · · · · · · · · · · · · · · · · process boundary · · · · · · · · · · │
├─────────────────────────────────────────────────────────────────────┤
│ 3. HTTP daemon    server/routes.go   gin handlers (Generate/Chat/…)  │
├─────────────────────────────────────────────────────────────────────┤
│ 4. Scheduler      server/sched.go    ★ fit · place · evict · keepalive│
│  · · · · · · · · · · · · · · · · process boundary · · · · · · · · · · │
├─────────────────────────────────────────────────────────────────────┤
│ 5. Runner         llm/llama_server.go  spawns + drives llama-server  │
├─────────────────────────────────────────────────────────────────────┤
│ 6. Model runtime  llama-server (C/C++)  GGML tensors on CPU/GPU      │
└─────────────────────────────────────────────────────────────────────┘
```

Two of those lines are **process boundaries**, and they're the crux of the whole system:

- Between **layer 2 and 3**: the CLI and the daemon are usually *different processes* — often the same
  binary, run twice. `ollama run` is an HTTP client that talks to `ollama serve` over `localhost:11434`.
- Between **layer 5 and 6**: the daemon and the model runtime are *always* different processes. The Go
  daemon **spawns** `llama-server` and talks to it over HTTP/SSE on a private port.

> 🧠 **Mental model:** **client → daemon → scheduler → runner → runtime.** Layers 1–2 are the same binary as
> 3–5 but a different process; layer 6 is a different binary *and* a different process. When something
> surprises you, first ask "which of these three processes is this happening in?" — the answer usually *is*
> the explanation.

---

## 1.3 The repo map

The directories you'll actually open, grouped by layer:

| Layer | Directory | What lives here |
|---|---|---|
| CLI | `cmd/` | `cmd.go` (every subcommand), `interactive.go` (the REPL) |
| API | `api/` | `client.go` (HTTP client + `stream`), `types.go` (every request/response) |
| Daemon | `server/` | `routes.go` (handlers + route table), `create.go`, `download.go`, `images.go`, `prompt.go` |
| Scheduler | `server/sched.go` | ★ the flagship — fit/place/evict/keepalive |
| Runner | `llm/` | `server.go` (the `LlamaServer` interface), `llama_server.go` (spawn + drive the subprocess) |
| Model artifact | `parser/`, `manifest/`, `fs/ggml/`, `fs/gguf/` | Modelfile parsing, manifests, GGUF reading |
| Native engine | `ml/`, `model/`, `kvcache/` | the *dormant* Go inference engine (Ch 5–6) |
| Hardware | `discover/` | CUDA/ROCm/Metal/Vulkan device discovery (Ch 7) |

> 📌 The single most cited file in this book is `server/sched.go` (1739 lines). The second is
> `llm/llama_server.go`. If you only deeply read two files, read those.

---

## 1.4 The end-to-end trace: `ollama run llama3 "hi"`

Here is one request, all the way down and back. Open `../ollama` and follow along — every step resolves.

**Down (your keystroke → the runtime):**

1. **Process start.** `main()` builds the cobra tree and executes it (`main.go:11`); cobra dispatches to the
   `run` subcommand.
2. **Heartbeat / auto-start.** The `run` command's `PreRunE` is `checkServerHeartbeat` (`cmd/cmd.go:2060`):
   it pings the daemon and, if nothing answers, starts it. So `ollama run` *guarantees* a daemon exists
   before doing anything else.
3. **Build run options.** `RunHandler` (`cmd/cmd.go:712`) parses flags, reads any stdin, and sets
   `opts.Prompt`. With a prompt present it skips the interactive REPL.
4. **One-shot generate.** `RunHandler` calls `generate(cmd, opts)` (`cmd/cmd.go:1865`), which assembles an
   `api.GenerateRequest` and calls `client.Generate(ctx, &request, fn)` — where `fn` prints each chunk.
5. **POST + stream.** `Client.Generate` (`api/client.go:277`) delegates to `Client.stream`
   (`api/client.go:170`), which issues `POST /api/generate` and reads the response **line by line** with a
   `bufio.Scanner`, calling the callback per NDJSON line.
6. **The daemon receives it.** The route `POST /api/generate` is bound to `GenerateHandler`
   (`server/routes.go:256`), which binds the JSON into an `api.GenerateRequest`.
7. **Schedule a runner.** The handler calls `scheduleRunner` (`server/routes.go:205`), which loads the model
   definition and asks the scheduler: `s.sched.getRunner(...)`. It then **blocks on a `select`** waiting for
   either a ready runner or an error.
8. **The scheduler hands one back.** `getRunner` (`server/sched.go:165`) builds an `LlmRequest` with
   `successCh`/`errCh` channels; if a suitable runner is already loaded it's reused immediately, otherwise
   the request goes onto `pendingReqCh` and the scheduler's background loop loads it (Chapter 3 is this
   step, in full). When ready, the runner arrives on `successCh`.
9. **Generate tokens.** Back in `GenerateHandler`, a goroutine calls `r.Completion(ctx, …, func(cr){…})`
   (around `server/routes.go:619`–`:624`). `Completion` is a method on the `LlamaServer` interface
   (`llm/server.go:59`); the concrete implementation POSTs to the `llama-server` subprocess and reads its
   SSE token stream (Chapter 4).

**Up (the runtime → your screen):**

10. **Map and enqueue.** Each `CompletionResponse` becomes an `api.GenerateResponse` and is pushed onto the
    handler's `ch` channel.
11. **Stream NDJSON back.** `streamResponse` (`server/routes.go` ~`:2070`) sets
    `Content-Type: application/x-ndjson` and uses gin's `c.Stream` to flush each JSON object to the HTTP
    response as it arrives.
12. **Print.** The client's `bufio.Scanner` (step 5) hands each line to `fn`, which prints the token. Tokens
    appear in your terminal, live.

```text
   you ──"hi"──► run cmd ──► checkServerHeartbeat ──(daemon up?)──► generate ──► client.Generate
                                                                                      │ POST /api/generate
   ════════════════════════════ HTTP :11434 ═══════════════════════════════════════ │ ═══════════
                                                                                      ▼
                       GenerateHandler ──► scheduleRunner ──► sched.getRunner ◄──pendingReqCh── [Ch 3]
                                                                  │ successCh
                                                                  ▼
                                       go r.Completion ──► LlamaServer ══HTTP/SSE══► llama-server (C/C++)
                                                                  │ tokens                      │ decode
                                       CompletionResponse ──► ch ──► streamResponse ◄───────────┘
   ◄══════════════════════════ NDJSON, one line per token ═══════════════════════════
   bufio.Scanner ──► fn ──► token printed
```

> 🧠 **Mental model:** the request crosses two process boundaries (CLI↔daemon, daemon↔runtime) and the
> response streams back across both. Every "instant"-feeling reply is this round trip — and the only reason
> the *second* `ollama run` feels instant is that step 8 found the runner already loaded. That single
> reuse-vs-load fork is the whole subject of Chapter 3.

---

## 1.5 Lab 1 — see all three processes at once

Make the layer model physical: watch the daemon, the runner subprocess, and the client all exist at the same
time.

```bash
# terminal A: the daemon (or use the installed `ollama serve`)
ollama serve

# terminal B: start a model, then in terminal C inspect the processes
ollama run llama3.2 "write a haiku about edge devices"

# terminal C: while it's loaded
ollama ps                       # the daemon's view of loaded runners
ps aux | grep -E "ollama|llama-server" | grep -v grep
```

> 🧪 **Record in `labs/lab1-trace.md`:** the `ollama ps` table (model, size, processor, until), and the
> `ps` lines showing **two** processes — the `ollama` daemon and a `llama-server` (or `…runner`) child.
> **Expected:** `ollama ps` shows one loaded model with a `keep_alive` expiry a few minutes out, and `ps`
> shows the daemon *plus* a separate runner process — the layer-5/6 boundary from §1.2, made of real PIDs.
> Wait ~5 minutes idle and re-run `ps`: the runner is gone. You just watched keep-alive eviction (Chapter 3)
> without reading a line of `sched.go`.

---

## 1.6 Checkpoint

1. Name the six layers top to bottom, and the two that are process boundaries.
2. In which process does `GenerateHandler` run? In which does the GGML matrix multiply run?
3. What guarantees a daemon exists by the time `ollama run` sends its first request?
4. At step 8, what are the two outcomes of `getRunner`, and which one makes the second `run` feel instant?
5. What content type does the daemon stream back, and what on the client turns that stream into printed
   tokens?
6. You see a model using system RAM instead of the GPU. Which layer owns that decision, and which file would
   you open first?

> If #1 or #2 is shaky, re-read §1.2 — every later chapter assumes you can place a behavior in the right
> process. If #4 is shaky, re-read §1.4 step 8; that fork is the flagship.

---

## 🔌 Connect to your past (QCS605 / Hexagon DSP)

This layer model is the block diagram you used to draw for an edge-inference stack, just relabeled. Your
host app issued a request; a runtime layer decided whether the model was already resident on the DSP or had
to be loaded; the DSP did the compute; results streamed back. Ollama's layers 3–6 are that runtime, and the
"is it already loaded?" fork in step 8 is the same residency decision you optimized around — because on the
QCS605, a cold model load (DMA the weights, set up the graph) dominated latency, exactly as a cold runner
load dominates here. The difference is where the boundary sits: you crossed an on-chip ARM↔DSP boundary with
shared memory and mailboxes; Ollama crosses an OS process boundary with HTTP. The *shape* — control plane in
front of an accelerator runtime, with a residency cache in between — is identical, and recognizing it means
you already understand why Ollama is built the way it is. The next chapter zooms into what, exactly, gets
"loaded": the model artifact.

**Next:** [Chapter 2 — Models: Modelfiles, Manifests, Blobs & GGUF →](02-models-modelfiles-and-gguf.md)
