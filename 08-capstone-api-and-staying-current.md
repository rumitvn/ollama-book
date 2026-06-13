# Chapter 8 — Capstone: The API Surface & Staying Current

> **Goal:** Tie the system together at its edges and learn to keep your map current. We tour the public API
> catalog, the route table, the **OpenAI-compatibility** layer (how `/v1/chat/completions` becomes a native
> Ollama chat), and prompt **templating** — then you read a real merged Ollama PR unaided and re-sync the
> book's citations after re-pinning to a newer tag. Grounded in `ollama/ollama` at **`v0.30.8`** (`12e0437`).

---

## 8.1 Why it matters

You now understand Ollama from the keystroke down to the GPU. This chapter closes the ring at the top — the
HTTP surface every client touches — and then hands you the one skill a from-the-source book exists to give:
the ability to keep reading the source *after* the book is done. Ollama ships constantly; a pinned book is a
snapshot. The capstone is learning to re-pin, re-verify, and read a live PR — so the map stays yours.

---

## 8.2 The API catalog

Every request and response is a struct in `api/types.go`. The top-level shapes:

| Type | Line | Endpoint |
|---|---|---|
| `GenerateRequest` | `api/types.go:62` | `POST /api/generate` |
| `ChatRequest` | `api/types.go:147` | `POST /api/chat` (carries `Messages` + `Tools`) |
| `EmbedRequest` | `api/types.go:613` | `POST /api/embed` |
| `CreateRequest` | `api/types.go:666` | `POST /api/create` |

The most consequential struct is `Options` (`api/types.go:582`) — the sampling knobs — which **embeds**
`Runner` (`api/types.go:602`). That embedding encodes a real architectural rule you've seen throughout the
book:

- **`Options`** (predict-time): `Temperature`, `TopP`, `TopK`, `Seed`, `NumPredict`, `Stop` — applied per
  request, forwarded to the runner (Chapter 4).
- **`Runner`** (load-time): `NumCtx`, `NumBatch`, `NumGPU`, `MainGPU`, `UseMMap` — baked in when the model is
  *loaded*.

> 🧠 **Mental model:** the `Options`/`Runner` split *is* the reload rule. Change a `Runner` field (`num_ctx`,
> `num_gpu`) and the scheduler must reload the runner with a new memory footprint (Chapters 3, 6). Change an
> `Options` field (`temperature`) and it's just a different value forwarded on the next `Completion`. When
> someone asks "why did changing num_ctx reload my model but changing temperature didn't?" — point here.

---

## 8.3 The route table

All routes register in `GenerateRoutes` (`server/routes.go:1794`). The core inference + management surface:

| Method | Path | Handler |
|---|---|---|
| POST | `/api/generate` | `GenerateHandler` (`server/routes.go:256`) |
| POST | `/api/chat` | `ChatHandler` (`server/routes.go:2422`) |
| POST | `/api/embed` | `EmbedHandler` (`server/routes.go:754`) |
| POST | `/api/create` | `CreateHandler` (`server/create.go:50`) |
| POST | `/api/pull` · `/api/push` | `PullHandler` · `PushHandler` |
| GET | `/api/tags` · `/api/ps` | `ListHandler` · `PsHandler` |
| POST | `/api/show` | `ShowHandler` |

And the OpenAI-compatible surface — every one is an **existing native handler with a translation middleware
in front**:

| Method | Path | Middleware → Handler |
|---|---|---|
| POST | `/v1/chat/completions` | `ChatMiddleware()` → `ChatHandler` (`server/routes.go:1869`) |
| POST | `/v1/completions` | `CompletionsMiddleware()` → `GenerateHandler` |
| POST | `/v1/embeddings` | `EmbeddingsMiddleware()` → `EmbedHandler` |
| GET | `/v1/models` | `ListMiddleware()` → `ListHandler` |

> 💡 **Tip:** there is no separate "OpenAI server." `/v1/*` is the same daemon, same handlers, with a request/
> response adapter bolted on. That's why every Ollama model is instantly usable from any OpenAI SDK — point
> the base URL at `localhost:11434/v1` and the middleware does the rest.

---

## 8.4 The OpenAI translation, in one trace

`/v1/chat/completions` is the canonical example. The middleware rewrites the request in place, swaps the
response writer, and calls the native handler — which never knows it's serving OpenAI.

1. The route puts `middleware.ChatMiddleware()` (`middleware/openai.go:408`) ahead of `s.ChatHandler`.
2. The middleware binds the OpenAI JSON, then calls `openai.FromChatRequest` (`openai/openai.go:482`): it
   walks OpenAI `messages` (string, multimodal, tool) into `[]api.Message`, and maps sampling params
   (`max_tokens` → `num_predict`, `temperature`, `top_p`, `seed`, `stop`) into an Ollama options map.
3. It re-encodes the translated `api.ChatRequest` as the request body and wraps `c.Writer` in a `ChatWriter`,
   then calls `c.Next()` — and `ChatHandler` (`server/routes.go:2422`) runs as normal.
4. On the way out, `ChatWriter` converts each native `api.ChatResponse` back: streaming frames via
   `ToChunks`, or a single `chat.completion` object via `ToChatCompletion` (`openai/openai.go:262`, complete
   with `system_fingerprint: "fp_ollama"`).

```text
OpenAI JSON ─► /v1/chat/completions ─► ChatMiddleware (openai.go:408)
                  ├─ FromChatRequest  → api.ChatRequest        (openai.go:482)
                  ├─ rewrite body, wrap writer
                  └─ c.Next() ─► ChatHandler (native)          (routes.go:2422)
                                     │ streams api.ChatResponse
                  ChatWriter ◄───────┘
                  └─ ToChunks / ToChatCompletion → OpenAI JSON  (openai.go:262)
```

---

## 8.5 Prompt templating

Before the runner ever sees text, the messages become a single prompt string. `chatPrompt`
(`server/prompt.go:23`) does two jobs: **fit the history to the context window** (drop oldest messages,
always keep system + the last message, count ~768 tokens per image, until it fits `num_ctx`) and **render**.
Rendering calls the model's `Template.Execute` (`template/template.go:257`), where the prompt template — a Go
`text/template` parsed by `Parse` (`template/template.go:145`) — turns `{Messages, Tools, System, Think}` into
the exact string format the model was trained on. Tools, system prompts, and the open assistant slot for
generation are all rendered here.

> 📌 The template itself usually comes from the GGUF's `tokenizer.chat_template` metadata (Chapter 2),
> fuzzy-matched against bundled templates at create time. So the chat format is *part of the model artifact* —
> which is why two models answer the same `/api/chat` call with completely different prompt strings under the
> hood.

---

## 8.6 Capstone exercise — read a real PR unaided

This is the graduation. Pick a recently merged PR that touches a subsystem you now know, and read it without
help.

```bash
cd ../ollama
gh pr list --state merged --limit 30          # or browse github.com/ollama/ollama/pulls
# choose one touching server/sched.go, llm/llama_server.go, kvcache/, or discover/
gh pr view <NUMBER> --json title,files,body
gh pr diff <NUMBER>
```

> 🧪 **Record in `labs/lab8-pr.md`:** the PR number and title; which **layer** of the §1.2 model it touches;
> a 3–5 sentence summary of *what changed and why*, in your own words, citing the `file:line`s it modifies;
> and one sentence on how it would change a claim in this book. **Expected:** you can place the PR in the
> architecture, read its diff against the chapters you've studied, and explain its intent without external
> help. That's the whole point of the book — not that you memorized `v0.30.8`, but that you can read whatever
> Ollama becomes next.

---

## 8.7 Staying current — re-pinning the book

Ollama moves fast; your citations will drift. The re-sync ritual:

```bash
# 1. find the newest stable tag
gh api repos/ollama/ollama/tags --jq '.[0:5][].name'

# 2. re-clone at the new tag beside the book
cd ..
git clone --depth 1 --branch <NEW_TAG> https://github.com/ollama/ollama ollama-<NEW_TAG>

# 3. re-verify a sample of this book's anchor citations
cd ollama-<NEW_TAG>
grep -n 'func (s \*Scheduler) load'        server/sched.go     # Ch 3
grep -n 'func .*llamaServerRunner.*Completion' llm/llama_server.go  # Ch 4
grep -n 'func NewBackend'                  ml/backend.go       # Ch 5 — is the Go engine wired yet?
grep -n 'func (c \*Causal) Init'           kvcache/causal.go   # Ch 6
grep -n 'func cudaJetpack'                 discover/gpu.go     # Ch 7
```

> ⚠️ Three things drift fastest and are worth re-checking deliberately: (1) **line numbers** everywhere —
> verify with `grep`/`sed`, never trust a stale number; (2) **the runner** — `llm/llama_server.go` is rewritten
> often; (3) **the Go engine's ignition** — re-run the §5.7 check for a `RegisterBackend("ggml", …)` *call*,
> because the day that appears, Chapter 5's "dormant" claim flips and your text models may start running
> in-process. When you re-pin, update `PINNED`/`UPSTREAM_PINNED` in `site_src/build_site.py` and rebuild.

---

## 8.8 Checkpoint

1. Why does changing `num_ctx` reload a model but changing `temperature` doesn't? Tie it to a struct in
   `api/types.go`.
2. How is the `/v1/*` OpenAI surface implemented relative to the native `/api/*` handlers?
3. Trace `/v1/chat/completions`: name the middleware, the inbound converter, and the outbound converter.
4. What two jobs does `chatPrompt` do, and where does a model's chat template originally come from?
5. Re-pinning: which three things drift fastest, and how do you re-verify each?
6. Pick any chapter's flagship function — what `grep` confirms it still exists on a new tag?

> If #2 or #3 is shaky, re-read §8.3–§8.4 — "OpenAI is a middleware over native handlers" is the cleanest
> capstone insight. If #5 is shaky, re-read §8.7; staying current is the skill this whole book was building
> toward.

---

## 🔌 Connect to your past (QCS605 / Hexagon DSP)

You finish where your instincts started. The API surface here is the same thing you exposed above your DSP
inference stack — a stable contract that hid a churning, hardware-specific runtime underneath. The
`Options`/`Runner` split is the load-time-vs-runtime parameter distinction you enforced so a caller couldn't
accidentally trigger a model reload by tweaking a sampling knob. The OpenAI middleware is the protocol-shim
pattern you wrote whenever a new client needed to speak to the same engine through a different wire format —
translate at the edge, keep the core pristine. And the staying-current ritual is the discipline you lived on
every silicon respin: never trust last quarter's offsets, re-verify against the actual build, and watch the
load-bearing components for the moment they get replaced. That last instinct is the most valuable thing this
book can leave you with. Ollama is mid-migration — a C++ subprocess today, a native Go engine tomorrow — and
because you read it from the source, you'll see the switch flip the day it happens, in a `RegisterBackend`
call, and you'll know exactly what it means. You didn't learn `v0.30.8`. You learned to read Ollama.

**Next:** [Glossary & Source Index →](reference/glossary.md) · or revisit the
[flagship](03-the-scheduler-and-runner-lifecycle.md).
