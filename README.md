# Understanding `ollama`

### A from-the-source book on Ollama internals

> A self-paced, hands-on study guide that turns the `ollama/ollama` repository into something you
> genuinely *understand* — not just `ollama run llama3` and watch tokens appear.

---

## Who this book is for (you)

You spent years on the **other** side of on-device inference. On the **QCS605** you fought for every
megabyte and every milliwatt — quantizing models to fit the **Hexagon DSP**, hand-scheduling work across
the compute islands, deciding what ran on the DSP vs the CPU vs the GPU, and measuring the cost of a
context switch in cycles. Inference at the edge was never "load the model and go"; it was a memory budget,
an accelerator-offload decision, and a runtime scheduler, all at once.

Ollama is that same problem, grown up and wearing a friendly CLI. You type `ollama run`, a model you may
never have downloaded appears, loads onto whatever accelerator you happen to have, answers, and quietly
unloads itself a few minutes later. That invisibility is not magic — it is exactly the discipline you used
to do by hand, now written in Go: **a daemon that decides what fits where, keeps it alive only as long as
it's wanted, and streams tokens out of a model engine running underneath.**

This book opens the box. By the end you'll be able to take a single `ollama run llama3 "hi"`, predict the
exact path it takes from the CLI through the HTTP daemon, into the **scheduler** that estimates VRAM and
picks a GPU, out to the **runner** that actually generates tokens, and back as a stream — and point to the
precise `.go` file and line where each decision is made.

---

## What you'll be able to do

- **Trace a request end-to-end** — from `ollama run` in your terminal through the API client, the gin
  daemon's `GenerateHandler`, `scheduleRunner`, the scheduler's `GetRunner`, the runner's completion
  stream, and back out as NDJSON, naming every hop by `file:line`.
- **Read the scheduler** — how `sched.go` estimates a model's VRAM footprint, applies the **80%-fit rule**
  to choose a GPU, evicts a resident model to make room, shrinks `num_ctx` on an out-of-memory load, and
  arms a `keep_alive` timer to unload an idle runner.
- **Explain what a "model" is** — the Modelfile parser, the OCI-style manifest and content-addressed blob
  store under `~/.ollama/models`, and the GGUF file whose KV metadata the scheduler weighs.
- **Understand the runner boundary** — why, at this version, Ollama spawns a prebuilt **`llama-server`
  C++ subprocess** and talks to it over HTTP/SSE, and where the **native Go inference engine** that is
  meant to replace it lives (and why it isn't wired in yet).
- **Reason about memory and hardware** — how the **KV cache** size falls out of `ctx × layers × kv-heads`,
  how Ollama discovers CUDA / ROCm / Metal / Vulkan devices, and how it treats a **Jetson** or an
  integrated GPU differently from a discrete card.

---

## How this book is built (the grounding contract)

Every claim is **grounded in source you can open**:

- 📌 **Pinned ref.** This book is written against Ollama **`v0.30.8`** (commit `12e0437`). A read-only clone
  lives beside the book at `../ollama`; the code we cite is Go under `server/`, `llm/`, `ml/`, `kvcache/`,
  `discover/`, and friends.
- 🔎 **`file:line` citations.** Every walkthrough cites exact locations like `server/sched.go:492`. Open the
  clone and read along — the line numbers resolve to the symbol described.
- 🧪 **Labs you run.** Each chapter ends with a small lab you run yourself against your own `ollama serve`,
  with `curl` and the CLI, and a stated *expected* result you record in `labs/`.

> ⚠️ Ollama ships fast — sometimes several tags a week. When you re-pin to a newer tag, line numbers will
> drift and whole subsystems (especially the runner) may be rewritten. Chapter 8 shows you how to re-sync.

> 🧠 **Mental model:** this is not "the Ollama docs, longer." The docs teach you to *use* Ollama. This book
> teaches you to *read* Ollama — so that when a model won't fit, or reloads when you didn't expect it to, you
> know which file to open.

---

## The curriculum

Nine chapters, **00–08**, with **Chapter 03 (the scheduler) as the flagship** — the deepest chapter, where
the "how does this actually work" core lives.

| # | Chapter | Weight |
|---|---------|--------|
| 00 | Environment & a Go refresher | Foundation |
| 01 | Mental model & repo map | Foundation |
| 02 | Models: Modelfiles, manifests, blobs & GGUF | Core |
| 03 | **★ The scheduler & the runner lifecycle** | **Flagship** |
| 04 | The runner & the streaming completion loop | Core |
| 05 | Two backends: llama.cpp cgo & the native Go engine | Core |
| 06 | KV cache & memory management | Application |
| 07 | Hardware discovery & GPU/accelerator offload | Application |
| 08 | Capstone: the API surface & staying current | Mastery |

Depth is intentionally weighted toward **03**. The scheduler is where Ollama earns its "just works"
reputation — it is the part doing the work you used to do by hand on the Hexagon — and it rewards the
deepest read.

---

## Per-chapter shape

Every chapter follows the same rhythm:

1. **Goal** — one paragraph, with the pinned ref.
2. **Why it matters** — the problem this layer solves.
3. **Mental model + ASCII diagram** — a picture to hold in your head.
4. **Guided source read** — exact `file:line` citations into `../ollama`.
5. **Lab** — commands you run, with an expected observation, recorded in `labs/`.
6. **Checkpoint** — 4–6 questions; if one is shaky, it points you back to the section to re-read.
7. **🔌 Connect to your past** — a bridge from the concept to your **QCS605 / Hexagon DSP** edge-inference
   work: memory budgets, accelerator offload, and runtime scheduling.

---

## Pace

This is a two-to-three week book if you do the labs. A reasonable cadence:

- **Days 1–2:** Chapters 00–01 (setup + mental model).
- **Days 3–4:** Chapter 02 (what a model is).
- **Days 5–8:** Chapter 03 — the flagship. Don't rush it.
- **Days 9–11:** Chapter 04 (the runner).
- **Days 12–14:** Chapter 05 (the two backends).
- **Days 15–18:** Chapters 06–07 (KV cache + hardware).
- **Days 19+:** Chapter 08 (capstone) and a re-read of anything shaky.

---

## Progress checklist

- [ ] 00 — green build of Ollama from source, Go concurrency idioms refreshed
- [ ] 01 — traced one `ollama run` request end-to-end
- [ ] 02 — explained the manifest/blob layout and what GGUF KV the scheduler reads
- [ ] 03 — explained VRAM fitting, the 80% rule, eviction, OOM reduction, and keep-alive ★
- [ ] 04 — explained the `llama-server` subprocess boundary and the SSE stream
- [ ] 05 — explained the dormant native Go engine and why the C++ subprocess still runs inference
- [ ] 06 — derived KV-cache size from `ctx × layers × kv-heads` and named the cache variants
- [ ] 07 — explained device discovery and the offload (placement + fit) decision
- [ ] 08 — read a real Ollama PR unaided

---

## Layout

```text
ollama-book/
├── README.md                 ← you are here
├── 00..08-*.md               ← the nine chapters (03 is the flagship)
├── labs/                     ← lab notes + a runnable ollama-hello artifact
│   ├── README.md
│   ├── dev-baseline.md
│   └── ollama-hello/
├── reference/glossary.md     ← terms by category + a Key-files source index
├── diagrams/                 ← (placeholder)
└── site_src/build_site.py    ← the static-site generator (RumitX kit)
```

The companion clone is at `../ollama`, pinned to `v0.30.8`. Keep it open.

**Start:** [Chapter 0 — Environment & a Go Refresher →](00-environment-and-go-refresher.md)

---

*A RumitX publication · [rumitx.com](https://rumitx.com)*
