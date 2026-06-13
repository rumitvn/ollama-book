# `ollama-hello` — the lab artifact

A deliberately tiny custom model plus a raw-`curl` chat script. It exists so the labs can poke the daemon's
real API and watch the architecture from this book happen on your own machine. Nothing here builds Ollama —
it all runs against your installed `ollama serve`.

## Files

| File | What it is | Chapter it illuminates |
|---|---|---|
| `Modelfile` | a `FROM llama3.2` recipe with a `SYSTEM` prompt + params | **Ch 2** — `ollama create` → manifest over blobs |
| `chat.sh` | `curl` against `/api/generate`, streaming | **Ch 1 & 4** — the request path + the SSE/NDJSON stream |

## Run it

```bash
# prerequisites: a running daemon and the base model
curl -s http://localhost:11434/api/version
ollama pull llama3.2

# 1. build the custom model — watch how cheap it is (weights already present)
ollama create ollama-hello -f Modelfile

# 2. confirm it became a manifest over content-addressed blobs (Ch 2)
cat ~/.ollama/models/manifests/registry.ollama.ai/library/ollama-hello/latest | python3 -m json.tool

# 3. chat with it through the raw API (Ch 1 & 4)
./chat.sh "name three edge AI devices"
STREAM=false ./chat.sh "what are you?"     # one object instead of a token stream
```

## What to notice (mapped to chapters)

- **`ollama create` is nearly instant and adds almost no disk (Ch 2).** The big `…image.model` weights blob
  is already present and shared by digest; `create` only writes the tiny new system/params blobs and a new
  manifest. Look at the manifest's `layers[]`: one large digest (weights, shared with `llama3.2`) plus small
  ones (your `SYSTEM`, params, template).
- **`chat.sh` streams (Ch 4).** With `-N`, each token arrives as its own `{"response":"…","done":false}`
  NDJSON line, ending in a `"done":true` object with timings — because the daemon is relaying the runner's
  SSE stream one token at a time.
- **The Options/Runner split (Ch 8).** Editing `temperature` in the `Modelfile` and re-creating doesn't force
  a runner reload; editing `num_ctx` does, because it changes the model's memory footprint (Ch 3 & 6).
- **The scheduler is watching (Ch 3).** After you chat, run `ollama ps` — your model is resident with a
  keep-alive timer counting down. Leave it idle and it unloads itself.

## Clean up

```bash
ollama rm ollama-hello
```

(The shared `llama3.2` weights blob stays — other models reference it. That's the content-addressed store
doing its job.)
