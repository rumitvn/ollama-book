# Chapter 5 — Two Backends: llama.cpp cgo & the Native Go Engine

> **Goal:** See Ollama mid-migration. There are *two* inference engines in the tree: the **production** one
> (the llama.cpp `llama-server` subprocess from Chapter 4) and a **native Go ML engine** (`ml/` + `model/`)
> that is fully built as a framework but **not yet wired in** at this tag. We read the Go engine's
> `Backend`/`Tensor` interfaces, its reflection-driven tensor binding, and one concrete model's forward
> pass — and we pin down exactly why it's dormant. Grounded in `ollama/ollama` at **`v0.30.8`** (`12e0437`).

---

## 5.1 Why it matters

If you only read Chapter 4 you'd conclude "Ollama is a thin wrapper over llama.cpp." That was true for years
and is *still* how text models run today. But it's not the whole story, and the rest of the story is the most
interesting strategic bet in the repo: Ollama is building its **own** inference engine in pure Go — model
architectures, tensor ops, KV cache, the lot — to eventually stop depending on the llama.cpp subprocess. At
`v0.30.8` that engine is present, compiles, has real model implementations… and runs nothing for GGUF text,
because one registration call is missing. Reading both engines side by side teaches you what an inference
backend actually *is*, and reading the seam between them teaches you how a big project migrates a load-bearing
component without a flag day.

> 🧠 **Mental model:** two engines, one socket of intent. The **llama.cpp** engine is the incumbent — a C++
> subprocess, reached over HTTP (Ch 4). The **Go** engine is the challenger — in-process, interface-driven,
> reached through `ml.Backend`. The incumbent serves all your text models today; the challenger is wired up
> but switched off.

---

## 5.2 Clearing up the "cgo" myth

The chapter title says "llama.cpp cgo" because that's the folk understanding — but the precise truth at this
tag matters. **There is no cgo bridge from Go into llama.cpp/ggml.** llama.cpp is compiled into the separate
`ollama-llama-server` C/C++ executable (`llama/server/CMakeLists.txt:2`) and reached as a subprocess (Chapter
4). The cgo that *does* exist in the tree is for other things entirely: hardware probing (`discover/`), the
macOS desktop app (`app/`), and the experimental Apple-Silicon **MLX** runner (`x/mlxrunner/mlx/`). None of it
is a llama.cpp inference path.

> 📌 If a tutorial tells you "Ollama calls llama.cpp via cgo," it's describing an *older* Ollama. Pre-`v0.30`
> the project moved llama inference out of the Go process and into the `llama-server` subprocess. Cite the
> CMake project name and `LLAMA_CPP_VERSION` (`b9509`) when you want to prove it.

So the honest framing of "two backends" is: **a C++ subprocess engine (production)** vs **a native Go engine
(in development)** — not cgo vs subprocess.

---

## 5.3 The native engine's contract: `Backend`, `Context`, `Tensor`

The Go engine is defined by three interfaces in `ml/backend.go`. They're the in-process analog of the
`LlamaServer` boundary.

- **`Backend`** (`ml/backend.go:16`) — a loaded model's compute backend: `Load`, `Config`, `Get(name) Tensor`
  (fetch a weight by name), and `NewContext` (start building a compute graph).
- **`Context`** (`ml/backend.go:94`) — a graph-building scope: `Empty`/`Zeros`/`FromFloats` to make tensors,
  `Forward` to schedule an op, `Compute` to run the graph, `Layer(i)` to scope to a layer.
- **`Tensor`** (`ml/backend.go:130`) — the op surface: `Mulmat`, `RMSNorm`, `Softmax`, `Rows`,
  `Reshape`/`View`/`Permute`, and a fused `ScaledDotProductAttention`. This is a full neural-net IR expressed
  as Go method calls.

A backend registers itself by name via `RegisterBackend` (`ml/backend.go:78`), and a model is built by
`NewBackend` (`ml/backend.go:86`). And here is the smoking gun for "dormant" — `NewBackend` in full:

```go
func NewBackend(modelPath string, params BackendParams) (Backend, error) {
	if backend, ok := backends["ggml"]; ok {
		return backend(modelPath, params)
	}
	return nil, fmt.Errorf("unsupported backend")
}
```

`NewBackend` looks for a backend registered under `"ggml"`. **Nothing calls `RegisterBackend("ggml", …)` in
the tree** — the `ml/backend/ggml/` directory contains only C/C++ sources, no Go registration. So `NewBackend`
always falls through to `"unsupported backend"`, and `model.New` (`model/model.go:118`, which calls
`NewBackend`) has **no live caller** in non-test code. The framework is complete; the ignition wire is
unplugged.

---

## 5.4 Reflection: how GGUF tensor names bind to Go struct fields

The most elegant idea in the Go engine is how a model's weights get loaded. You don't write
`m.TokenEmbedding = backend.Get("token_embd")` for every tensor. Instead you *declare* the mapping with a
struct tag and let reflection do the binding.

A model is a Go struct whose fields are `ml.Tensor`s tagged with their GGUF names. From the `laguna` model
(`model/models/laguna/model.go:213`):

```go
type Model struct {
	// ...
	TokenEmbedding ml.Tensor   `gguf:"token_embd"`
	Layers         []Layer     `gguf:"blk"`
	OutputNorm     ml.Tensor   `gguf:"output_norm"`
	Output         ml.Tensor   `gguf:"output,alt:token_embd"`
}
```

When the model is constructed, `model.New` (`model/model.go:118`) builds the backend, finds the constructor
for the architecture (`modelForArch`, `:166`), and then `populateFields` (`model/model.go:180`) **walks the
struct by reflection**: for each `ml.Tensor` field it reads the `gguf:"…"` tag, builds the candidate tensor
name (handling `blk.N.` layer prefixes and `alt:` fallbacks), and calls `base.Backend().Get(name)` to bind
the actual weight. New model architectures register a constructor with `model.Register(name, New)` — `laguna`
does it at `model/models/laguna/model.go:441`.

> 🧠 **Mental model:** the struct tag *is* the weight map. `gguf:"token_embd"` means "fill this field from the
> tensor named `token_embd`." Reflection turns a declarative architecture description into a loaded model —
> no hand-written wiring, no name typos at call sites. It's the same trick Go's `encoding/json` uses, applied
> to neural-net weights.

---

## 5.5 One forward pass, expressed in Go

With weights bound, a forward pass is just method calls on `ml.Context`/`ml.Tensor`. The top-level entry is
`Model.Forward` (`model/models/laguna/model.go:412`): embed the input tokens, run each layer's attention +
MLP block (selecting the right KV cache — sliding-window or causal — per layer, the subject of Chapter 6),
apply the final `OutputNorm`, and project through `Output` to logits. Each layer's attention does the
familiar dance — Q/K/V projections, RoPE position encoding, the attention itself via the fused
`ScaledDotProductAttention`, then the output projection.

Contrast that with Chapter 4's llama.cpp path, where this entire loop is opaque C++ inside `llama-server` and
the Go side only sees SSE frames. **Same computation, two worlds:** in the subprocess engine it's a black box
you POST to; in the Go engine it's `ml.Tensor` method calls you can read line by line. That readability is
exactly the point of building the Go engine — it makes new architectures Go code instead of upstream C++
patches.

```text
 Production (today, Ch 4)                 Native Go engine (built, dormant)
 ─────────────────────────               ──────────────────────────────────
 GGUF ─► llama-server (C++)              GGUF ─► model.New ─► NewBackend("ggml")  ✗ unregistered
          opaque decode loop                       │            → "unsupported backend"
          POST /completion ─► SSE                   ▼
                                          populateFields: gguf tags → Backend.Get(weight)
                                                   ▼
                                          Model.Forward: ml.Context/ml.Tensor ops (readable Go)
```

---

## 5.6 Why two engines? The migration story

This dual structure isn't an accident or dead code — it's a migration in progress. llama.cpp gives Ollama
day-one support for hundreds of model architectures and every quantization, battle-tested on every GPU. But
it's a foreign C++ dependency reached across a process boundary, which makes new-architecture support gated on
upstream and makes features like fine-grained memory control awkward. The Go engine trades that for full
control: in-process, debuggable, with architectures written as Go. The strategy is to grow the Go engine
behind the scenes — real models like `laguna` and the multimodal paths already live there — and switch
engines per-architecture when the Go version is ready, without ever breaking the llama.cpp path users rely
on. At `v0.30.8` the switch for GGUF text is still off (the missing `RegisterBackend`), which is why your
`llama3` still runs in the subprocess.

> ⚠️ This is the fastest-moving part of the codebase. By the time you re-pin to a newer tag, the Go engine
> may be wired for some architectures. The *method* — read `NewBackend` and grep for `RegisterBackend` calls
> — is how you'll know which engine actually runs a given model on *your* version. Chapter 8 makes re-checking
> this a habit.

---

## 5.7 Lab 5 — prove which engine runs your model

Confirm from the source that the Go engine is dormant, then confirm from the runtime that llama.cpp runs your
model.

```bash
cd ../ollama
# 1. is any ggml backend registered? (the ignition wire)
grep -rn "RegisterBackend" --include="*.go" .            # expect: only the definition, no call
# 2. does NewBackend have a live (non-test) caller chain for text models?
grep -rn "model.New(" --include="*.go" . | grep -v _test  # expect: nothing
# 3. which models ARE implemented in the Go engine?
ls model/models/
# 4. runtime side: confirm a llama-server child serves your model (from Ch 4)
ollama run llama3.2 "hi" >/dev/null & sleep 2
ps aux | grep -E "llama-server|runner" | grep -v grep
```

> 🧪 **Record in `labs/lab5-backends.md`:** whether `RegisterBackend` is ever *called* (vs only defined); the
> list of `model/models/` architectures that exist in the Go engine; and the `ps` line proving a separate
> `llama-server`/runner process serves your text model. **Expected:** `RegisterBackend` appears only as a
> definition (no call), `model.New(` has no non-test caller, yet `model/models/` is full of real
> architectures — and meanwhile a `llama-server` subprocess is what actually answers your prompt. You've
> proven the migration state from both ends: framework present, ignition off, subprocess doing the work.

---

## 5.8 Checkpoint

1. Precisely: is there a cgo bridge from Go into llama.cpp at `v0.30.8`? If not, what *is* the llama.cpp
   integration, and where does the cgo in the tree actually go?
2. Name the three interfaces that define the native Go engine and one representative method of each.
3. Read `NewBackend`'s body from memory. Why does it return "unsupported backend," and what single thing is
   missing to light up the Go engine?
4. Explain the `gguf:"token_embd"` struct tag. What does `populateFields` do with it, and what well-known
   standard-library pattern is it modeled on?
5. Same model, two engines: where can you read the forward pass as line-by-line Go, and where is it an opaque
   subprocess?
6. Why does Ollama maintain two engines at once instead of just picking one?

> If #1 is shaky, re-read §5.2 — the cgo myth trips up almost everyone. If #3 is shaky, re-read §5.3; the
> missing `RegisterBackend` is the entire reason the Go engine is dormant, and it's the thing to re-check on
> every new tag.

---

## 🔌 Connect to your past (QCS605 / Hexagon DSP)

You have lived this exact migration, from the other direction. On the QCS605 the "incumbent engine" was the
vendor's optimized library — fast, broad, but a black box you reached across a boundary and couldn't easily
extend. Every time you needed an op the library didn't support, you faced the same choice Ollama faces:
keep patching around the foreign engine, or build your own. Ollama is building its own — and the `ml.Tensor`
interface (`Mulmat`, `RMSNorm`, fused attention) is precisely the op-set you'd have to implement and tune by
hand for the Hexagon's vector units. The reflection-based weight binding would have saved you days of the
brittle "load tensor 47 into scratch region 3" wiring you wrote by hand. And the dual-engine strategy —
ship behind the proven path, switch per-architecture when ready, never break users — is the only sane way to
replace a load-bearing accelerator runtime, which is exactly the migration you'd have killed for instead of
a risky big-bang rewrite. The lesson is portable and you already half-knew it: own the hot loop *eventually*,
but earn the switch one architecture at a time. Next we go inside the memory that makes that hot loop fast on
both engines — the KV cache.

**Next:** [Chapter 6 — KV Cache & Memory Management →](06-kv-cache-and-memory.md)
