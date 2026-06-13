# Chapter 4 — The Runner & the Streaming Completion Loop

> **Goal:** Cross the boundary the scheduler has been launching across. Understand what a "runner" *is* at
> `v0.30.8` — a prebuilt **`llama-server` C/C++ subprocess** that the Go daemon locates, spawns, health-checks,
> and drives over HTTP/SSE — and trace one completion from the daemon's `Completion` call to the token stream
> it consumes. Grounded in `ollama/ollama` at **`v0.30.8`** (`12e0437`).

---

## 4.1 Why it matters

In Chapter 1 we drew a process boundary between the daemon (layer 5) and the model runtime (layer 6) and
promised to explain it. This is that chapter. It matters because the boundary is *not* what most people
assume. People assume Ollama links llama.cpp directly — calls into it via cgo, in-process. **It does not.**
At this version, the Go daemon builds a *separate executable*, `llama-server`, ships it, finds it on disk at
runtime, launches it as a child process, waits for it to come up, and then talks to it over a private HTTP
port using server-sent events. The Go side never sees a tensor. It's a client.

Knowing this resolves a whole class of confusion — why there's a second process in `ps` (Lab 1), why crashes
show up as "the runner exited," why sampling parameters are *forwarded* rather than applied in Go. Once you
see the daemon as an HTTP client of a subprocess, the design is obvious.

> 🧠 **Mental model:** the runner is a **sidecar**, not a library. `ollama serve` is to `llama-server` what
> your QCS605 host app was to the DSP firmware image: a separate binary, with its own lifecycle, that you
> load, hand work to, and stream results from across a boundary.

---

## 4.2 The interface and the dispatch

The contract is the `LlamaServer` interface (`llm/server.go:59`) from Chapter 0 — `Load`,
`WaitUntilRunning`, `Completion`, `Pid`, `Ping`, and friends. The scheduler holds one of these per resident
model and never knows what's behind it.

There's a naming trap worth clearing up. There *is* a `runner/runner.go` with an `Execute` dispatcher
(`runner/runner.go:10`), but at this tag it only routes the **image-generation** and **MLX** engines — not
the llama path. The thing that actually serves your GGUF text models is the concrete `LlamaServer`
implementation in `llm/llama_server.go`: `llamaServerRunner` (`llm/llama_server.go:110`), which the comment
describes plainly:

```go
// llamaServerRunner wraps an upstream llama-server process and implements the LlamaServer interface.
```

The scheduler wires `llm.NewLlamaServer` (`llm/server.go:108`) as its `newServerFn` — so **every GGML model
is served by a `llama-server` subprocess.** There is no in-process inference path for them.

---

## 4.3 Spawning the subprocess

`NewLlamaServer` (`llm/server.go:108`) clamps the context to the model's trained max, then builds a
`llamaServerRunner` via `NewLlamaServerRunner` (`llm/llama_server.go:709`). Construction ends by calling
`startProcess()` (`llm/llama_server.go:805`), which delegates to `startLlamaServer`
(`llm/llama_server.go:315`). That function is the heart of the boundary:

1. **Find the binary.** `FindLlamaServer()` (`llm/llama_server.go:306`) locates the right `llama-server-*`
   executable. The candidates are globbed from `build/llama-server-*/bin` and matched by accelerator name —
   `llama-server-cuda`, `llama-server-rocm`, `llama-server-darwin` (`llm/llama_binary.go:140`, `:167`). So
   the daemon picks the runner built for *your* hardware.
2. **Allocate a private port.** It asks the OS for a free TCP port on `localhost` (`llm/llama_server.go:323`)
   — the subprocess will listen there, reachable only locally.
3. **Build the argv.** A minimal flag set — `--model`, `--port`, `-c` (context), `-np` (parallel),
   `--no-webui` — and crucially it lets `llama-server` **auto-detect** most of the rest (including GPU layer
   count) rather than dictating it.
4. **Exec it.** `cmd = exec.Command(exe, params...)` (`llm/llama_server.go:393`), then `cmd.Start()`
   (`llm/llama_server.go:406`). A reaper goroutine runs `cmd.Wait()` so the daemon notices if the runner
   dies.

```text
 ollama serve (Go)                              llama-server (C/C++ child)
 ┌───────────────────────────┐                  ┌────────────────────────────┐
 │ NewLlamaServer  server.go  │  FindLlamaServer │  upstream llama.cpp + ggml │
 │   → NewLlamaServerRunner   │  (pick per-HW)   │  (CUDA / Metal / CPU)      │
 │   → startProcess :805      │  exec.Command    │                            │
 │   → startLlamaServer :315  ├─────────────────►│  loads GGUF, builds graph  │
 │                            │  :393 / :406     │  listens 127.0.0.1:<port>  │
 │ llamaServerRunner          │   HTTP / TCP     │                            │
 │   .Load → WaitUntilRunning ├──GET /health────►│  /health  → ok / loading   │
 │   .Completion → POST ──────├──POST /completion►│  decode loop, sample       │
 │   reaper: cmd.Wait()       │◄──SSE: data:{…}──┤  one token per event       │
 └───────────────────────────┘                  └────────────────────────────┘
```

---

## 4.4 Coming up: `Load` and the health poll

`Load` (`llm/llama_server.go:885`) doesn't load weights itself — the subprocess does. The Go side waits for
readiness via `WaitUntilRunning` (`llm/llama_server.go:1117`), which polls the subprocess's `/health`
endpoint in a loop until it reports ready, then parses the realized VRAM/layer split out of the runner's log
output and returns the device IDs. This is the asynchronous "wait until running" the scheduler's load
goroutine blocks on (Chapter 3, §3.4 step 5). If the runner can't fully offload, it returns
`ErrLoadRequiredFull` (`llm/server.go:20`) — the sentinel the scheduler turns into an eviction or an
"too large for system memory" error.

> 💡 **Tip:** because the runner is a separate process with a `/health` endpoint, "is the model ready?" is an
> HTTP poll, not a function return. This is exactly the readiness handshake you'd build for any accelerator
> that loads asynchronously — you don't block the host thread, you poll a status register.

---

## 4.5 The completion loop — the daemon as an SSE consumer

Here's the part that surprises people: **the decode loop runs entirely inside the C++ subprocess.** Batch
formation, the forward pass, sampling (temperature, top-k, top-p), the KV cache — all of it is llama.cpp's
job. The Go `Completion` method is a streaming HTTP client. Walk it (`llm/llama_server.go:1364`):

1. **Acquire a parallel slot.** A weighted semaphore gates how many concurrent completions one runner serves
   (its `-np` slots).
2. **Build the request.** A `llamaServerCompletionRequest` with `Stream: true`, `CachePrompt: true`, and the
   sampling knobs — `Temperature`, `TopK`, `TopP`, `MinP`, `Seed`. **These are forwarded to `llama-server`,
   not applied in Go.** Sampling happens in C++.
3. **POST.** To `http://127.0.0.1:<port>/completion` (`llm/llama_server.go:1460`).
4. **Stream.** Read the SSE body line by line with a `bufio.Scanner` (`llm/llama_server.go:1501`): strip the
   `data: ` prefix, unmarshal each frame, and **emit each token via the `fn` callback** — which is the
   closure from `GenerateHandler` that pushes onto the handler's `ch` channel (Chapter 1, steps 9–10). On the
   final `Stop` frame, build a closing response carrying the timings and `DoneReason`.

```text
Completion()  llama_server.go:1364
  ├─ sem.Acquire (one of -np slots)
  ├─ build llamaServerCompletionRequest{Stream, Temperature, TopK, TopP, Seed}   → forwarded to C++
  ├─ POST /completion                                       :1460
  └─ for scanner.Scan() over the SSE body:                  :1501
        strip "data: "  →  unmarshal  →  fn(CompletionResponse{token})   ──► handler's ch  ──► NDJSON
        on Stop: fn(final{timings, DoneReason})
   (batch / forward / sample / KV-cache all happen INSIDE llama-server)
```

So the token you see in your terminal was sampled in C++, serialized as one SSE frame, scanned in Go,
wrapped as an `api.GenerateResponse`, streamed as one NDJSON line, and printed by the client. The Go daemon's
entire role in generation is **plumb the stream**.

---

## 4.6 Lab 4 — talk to the runner's boundary directly

You can't reach the private runner port (it's chosen at random and bound to localhost for the daemon), but
you can observe the boundary from both sides.

```bash
# 1. watch the runner spawn: start with debug logging, then load a model
OLLAMA_DEBUG=1 ollama serve     # watch terminal A
ollama run llama3.2 "count to five" >/dev/null   # terminal B

# 2. in terminal A's logs, find: the llama-server binary path, the chosen port,
#    the /health polling, and "llama runner started"
# 3. confirm the streaming boundary by asking the daemon to stream:
curl -N http://localhost:11434/api/generate \
  -d '{"model":"llama3.2","prompt":"name three edge devices","stream":true}'
```

> 🧪 **Record in `labs/lab4-runner.md`:** from the debug log, the `llama-server-*` binary chosen (which
> accelerator?) and the private port; from the `curl -N`, the fact that you receive **one NDJSON object per
> token** (not one big response). **Expected:** the log shows the daemon picking a hardware-specific
> `llama-server` binary, binding it to a localhost port, polling `/health` until ready, and then streaming;
> the `curl -N` prints a sequence of `{"response":"…","done":false}` lines ending in a `"done":true` object
> with timings. You've now seen the subprocess boundary from the daemon's side and the SSE stream from the
> client's.

---

## 4.7 Checkpoint

1. At `v0.30.8`, how does the Go daemon run a GGUF model — in-process via cgo, or as a subprocess? Name the
   concrete type that implements `LlamaServer`.
2. Walk `startLlamaServer`: how is the binary chosen, how is the port chosen, and what does `exec.Command`
   launch?
3. Where does the forward pass and sampling actually happen? What is the Go `Completion` method's job?
4. How does the daemon know the runner is ready to serve? Why is it a poll and not a return value?
5. Trace one token from the subprocess to your terminal, naming the SSE→callback→channel→NDJSON hops.
6. What does `ErrLoadRequiredFull` signal, and which chapter-3 behavior does it trigger?

> If #1 or #3 is shaky, re-read §4.2 and §4.5 — the "daemon is an HTTP client of a C++ subprocess" fact is
> the whole chapter, and Chapter 5 depends on you holding it.

---

## 🔌 Connect to your past (QCS605 / Hexagon DSP)

This is the most literal bridge in the book. On the QCS605, your inference engine was a firmware image that
ran on the DSP — a separate execution unit you couldn't call like a function. You loaded it, you polled a
status register until it signaled ready, you handed it work descriptors, and you drained results from a
queue. `llama-server` is that DSP firmware image, and `llamaServerRunner` is your host-side driver: it finds
the right image for the hardware (`FindLlamaServer` picking `llama-server-cuda` vs `-rocm` is your
per-target firmware selection), launches it, polls `/health` like you polled that status register, and
streams tokens off an SSE queue the way you DMA'd inference outputs back. Even the detail that sampling
parameters are *forwarded* rather than computed host-side will feel familiar — you pushed config into the DSP
and let it own the inner loop, because round-tripping per-token decisions across the boundary would have been
absurd. The lesson Ollama makes explicit: keep the hot loop on the accelerator side of the boundary, and let
the control plane be a thin, cancellable stream consumer. Next we look at the *other* engine — the native Go
one that's meant to eventually replace this subprocess — and why it isn't running yet.

**Next:** [Chapter 5 — Two Backends: llama.cpp cgo & the Native Go Engine →](05-two-backends-llamacpp-and-the-go-engine.md)
