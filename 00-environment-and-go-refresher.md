# Chapter 0 — Environment & a Go Refresher

> **Goal:** Get a green build of Ollama from source with the Go toolchain, understand the one place it
> reaches into C/C++ (the vendored `llama-server`, built by CMake), and refresh the four Go idioms the
> codebase leans on hardest — **goroutines, channels, interfaces, and `context.Context`** — because the
> scheduler in Chapter 3 is nothing but those four idioms applied to the problem you used to solve by hand
> on the Hexagon. Grounded in `ollama/ollama` at **`v0.30.8`** (`12e0437`).

---

## 0.1 Why it matters

You can read Ollama without building it — but you shouldn't. The whole point of a from-the-source book is
that the clone beside you is *real*: you can `grep` it, you can `git log` it, you can build it and watch it
run. And Ollama specifically has a build story worth understanding up front, because it explains the single
most important architectural fact in the book: **the Go program you build is not the thing that runs your
model.** The Go side is a daemon, a scheduler, and a registry client. The actual matrix multiplies happen in
a separate C/C++ binary — `llama-server` — that the Go side compiles, ships, locates, and launches as a
subprocess. Knowing that from minute one will save you a lot of confusion in Chapters 4 and 5.

This chapter gets you a working clone and refreshes just enough Go that the later chapters read like prose
instead of syntax. If you're coming from C and DSP firmware, Go will feel like "C with a runtime that gives
you green threads and a garbage collector for free" — which is exactly the right intuition.

---

## 0.2 The module and the toolchain

Ollama is one Go module. The root `go.mod` tells you everything about the toolchain (`go.mod:1`, `go.mod:3`):

```go
module github.com/ollama/ollama

go 1.26.0
```

The entry point is tiny — `main.go:11`:

```go
func main() {
	cobra.CheckErr(cmd.NewCLI().ExecuteContext(context.Background()))
}
```

That's the whole program from Go's point of view: build a [cobra](https://github.com/spf13/cobra) command
tree (`cmd.NewCLI()`) and run it with a background `context.Context`. Every subcommand — `serve`, `run`,
`pull`, `create`, `ps` — hangs off that tree. The HTTP daemon, the scheduler, the model engine: all of it is
reached by dispatching one cobra subcommand.

The key external dependencies, each with a one-line job (all from `go.mod`):

| Dependency | Role |
|---|---|
| `github.com/spf13/cobra` | the CLI command framework (`ollama run`, `serve`, …) |
| `github.com/gin-gonic/gin` | the HTTP router for the REST API (`server/routes.go`) |
| `golang.org/x/sync` | concurrency primitives — the scheduler uses `semaphore.Weighted` |
| `github.com/charmbracelet/bubbletea` + `lipgloss` | the terminal UI (spinners, progress bars) |

> 📁 The two halves of the repo: the **Go** tree (`server/`, `llm/`, `ml/`, `cmd/`, `api/`, `discover/`,
> `kvcache/`, …) is what this book reads. The **C/C++** tree (`llama/`, `ml/backend/ggml/…`) is the vendored
> llama.cpp + ggml that becomes the runner binary. The file `LLAMA_CPP_VERSION` pins it: at this tag it
> reads `b9509`.

---

## 0.3 Building it — Go binary now, native runner later

For reading-and-citing, a plain Go build is all you need:

```bash
cd ../ollama
go build .          # produces ./ollama (the Go daemon + CLI)
./ollama --version
```

That gives you the daemon. To actually *run inference* from a source build you also need the native runner,
which is a CMake project — the root `CMakeLists.txt` drives it, and the runner's own
`llama/server/CMakeLists.txt:2` names it:

```cmake
project(ollama-llama-server C CXX)
```

So there are two artifacts: the Go `ollama` binary, and one-or-more `llama-server-*` binaries (per
accelerator: `llama-server-cuda`, `llama-server-rocm`, `llama-server-darwin`, …). The Go side finds the
right one at runtime — we'll see exactly where in Chapter 4.

> 💡 **Tip:** you do **not** need to compile the whole native tree just to follow this book. For every lab,
> install the normal prebuilt Ollama (`ollama serve` from the official package) and run the labs against
> *that*. The source clone is for reading and `grep`; the installed daemon is for the labs. Don't conflate
> them.

> ⚠️ Don't `make`/`cmake` the entire upstream tree "just to be safe." It pulls a full CUDA/ROCm toolchain
> and takes a long time. Build the Go binary (fast), read the C side, and run labs against installed Ollama.

---

## 0.4 Go refresher #1 — goroutines and channels (the scheduler's whole vocabulary)

A **goroutine** is a function call prefixed with `go` that runs concurrently on the Go runtime's scheduler
(green threads, multiplexed over OS threads). A **channel** is a typed, optionally-buffered pipe that
goroutines use to hand each other values safely. Together they are Go's answer to "how do independent units
of work talk without a lock around everything." If you spent 2021 hand-scheduling Hexagon vector work and
synchronizing it back to the ARM core, this is the same idea with the bookkeeping done for you.

You'll see the exact producer/consumer shape that defines the request path. In `GenerateHandler`, the
server makes a channel, fills it from a goroutine, and drains it elsewhere
(`server/routes.go:619`–`:624`):

```go
ch := make(chan any)
go func() {
	defer close(ch)
	// ... r.Completion(ctx, ..., func(cr llm.CompletionResponse) { ch <- /* a token */ })
}()
```

One goroutine produces tokens into `ch`; another (the HTTP streamer) consumes them. `defer close(ch)`
signals "no more values." That is the canonical Go streaming idiom, and Ollama uses it everywhere a model
emits a stream.

The other half is **`select`**, which waits on multiple channels at once. The scheduler's core loop is one
big `select` (`server/sched.go:221` is `processPending`, whose loop reads `ctx.Done()`, `pendingReqCh`, and
`unloadedCh`). And the bounded-queue idiom — "enqueue if there's room, otherwise reject" — is a `select`
with a `default` (`server/sched.go:200`–`:204`):

```go
select {
case s.pendingReqCh <- req:
default:
	req.errCh <- ErrMaxQueue
}
```

> 🧠 **Mental model:** goroutines are *workers*, channels are *conveyor belts*, `select` is a *worker
> waiting at several belts at once and acting on whichever moves first*. Hold that picture: Chapter 3 is one
> worker (`processPending`) watching three belts (new requests, finished requests, freed-VRAM signals).

---

## 0.5 Go refresher #2 — interfaces (the seam you'll cross constantly)

A Go **interface** is a set of method signatures. Any type with those methods satisfies it — implicitly, no
`implements` keyword. Interfaces are how Ollama hides "what kind of model runtime is this, really" behind a
single contract. The most important one in the whole book is `LlamaServer` (`llm/server.go:59`):

```go
type LlamaServer interface {
	// ... Load, WaitUntilRunning, Completion, Ping, Pid, ...
}
```

Handlers and the scheduler depend on this *interface*, not on the concrete subprocess-client type behind it.
That's the classic Go idiom **"accept an interface, return a struct"**: `scheduleRunner` returns its runner
typed as `llm.LlamaServer` (`server/routes.go:205`), so callers can only see behavior, never the messy
subprocess details. The native Go engine has its own analogous seam, `Backend` (`ml/backend.go:16`) — we'll
meet it in Chapter 5.

> 💡 **Tip:** when you want to know "what can actually happen here," find the interface and read its method
> set. The interface *is* the API surface between two subsystems. `LlamaServer` is the contract between the
> daemon and the model runtime; everything else is implementation.

---

## 0.6 Go refresher #3 — `context.Context` (cancellation, threaded everywhere)

A `context.Context` carries cancellation and deadlines down a call tree. When the caller cancels, every
function holding that context can observe it (via `<-ctx.Done()`) and bail out. The CLI wires SIGINT to a
context cancel (`cmd/cmd.go` around the generate path) so Ctrl-C stops a generation cleanly; the server
threads `c.Request.Context()` all the way into the scheduler and the runner's `Completion` call. Whenever
you see a function whose first parameter is `ctx context.Context`, read it as "this work can be cancelled."

The scheduler even uses a request's context-done as an *event*: when a request finishes (its context is
done), a watcher goroutine pushes the request onto `finishedReqCh` so the scheduler can decrement the
runner's refcount. Cancellation isn't just cleanup here — it's a scheduling signal.

---

## 0.7 Lab 0 — green build and a first trace

Build the Go binary from the clone and confirm the version, then prove to yourself that `ollama run` is
*just an HTTP client* by watching it talk to the daemon.

```bash
# 1. build the Go daemon from source
cd ../ollama
go build .
./ollama --version

# 2. in a second terminal, run the installed daemon (or ./ollama serve)
ollama serve

# 3. watch the API while you "run" a model
#    (this is the whole point: `ollama run` POSTs to the daemon)
curl -s http://localhost:11434/api/version
ollama run llama3.2 "say hi in 3 words"
```

> 🧪 **Record in `labs/lab0-build.md`:** the `go build` result and `./ollama --version` output; the
> `/api/version` JSON; and one sentence on what you observed. **Expected:** the source build produces a
> working `ollama` binary whose `--version` matches the tag you pinned, and `ollama run` produces tokens by
> POSTing to `localhost:11434` — i.e. the CLI is a client of the daemon, not the thing running the model.
> You've just confirmed the client/server split before reading a line of the scheduler.

---

## 0.8 Checkpoint

1. What does `main.go` actually do, in one sentence? What library turns argv into subcommands?
2. Name the two build artifacts a full source build produces. Which one runs your model's math?
3. Write the canonical Go streaming idiom (channel + goroutine + `defer close`). Where in `routes.go` does
   Ollama use it?
4. What is the `select { case …: default: … }` idiom for, and what does the scheduler use it to enforce?
5. What does it mean, in Go, for a type to "satisfy" the `LlamaServer` interface — and why does the daemon
   depend on the interface instead of the concrete type?
6. What does threading a `context.Context` buy you, and how does the scheduler reuse cancellation as a
   scheduling signal?

> If #2 is shaky, re-read §0.2–§0.3 — the Go-binary-vs-native-runner split is the spine of Chapters 4–5. If
> #3 or #4 is shaky, re-read §0.4; the scheduler in Chapter 3 is those two idioms and nothing more.

---

## 🔌 Connect to your past (QCS605 / Hexagon DSP)

On the QCS605 you lived the exact split this chapter sets up. The ARM core ran your control logic; the
Hexagon DSP ran the actual tensor kernels; and the two talked over a carefully managed boundary with its own
lifecycle and its own "is it ready yet" handshakes. Ollama's architecture is that pattern rebuilt in Go: the
`ollama` daemon is your ARM control plane, and `llama-server` is your DSP — a separate execution unit, with
its own process boundary, that the control plane spins up, waits on, feeds work, and tears down. The Go
idioms in §0.4–§0.6 are the toolkit for managing exactly that kind of boundary: goroutines and channels are
how you keep the control plane responsive while the accelerator grinds; `context` is your cancellation path
when the host changes its mind; interfaces are how you keep "which accelerator" from leaking into the control
logic. You used to write all of that by hand in C, with mailboxes and DMA and polling. The rest of this book
is watching someone do the same job with a runtime that hands you the mailboxes for free.

**Next:** [Chapter 1 — Mental Model & Repo Map →](01-mental-model-and-repo-map.md)
