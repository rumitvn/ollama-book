# Chapter 2 — Models: Modelfiles, Manifests, Blobs & GGUF

> **Goal:** Pin down what a "model" actually *is* to Ollama — not a file but a small OCI-style **manifest**
> pointing at content-addressed **blobs**, assembled from a **Modelfile**, with the weights themselves in a
> **GGUF** container whose KV metadata the scheduler later weighs. We read the Modelfile parser, the on-disk
> layout under `~/.ollama/models`, and the GGUF reader. Grounded in `ollama/ollama` at **`v0.30.8`**
> (`12e0437`).

---

## 2.1 Why it matters

The scheduler in Chapter 3 makes life-or-death (well, fit-or-evict) decisions about a model *before any
inference runs*. To do that it needs to know the model's shape — how many layers, how wide the embeddings,
how many KV heads — without loading the weights into VRAM. All of that comes from the model artifact: the
GGUF metadata and the manifest that references it. So before you can read the scheduler, you have to know
exactly what it's reading. This chapter is that prerequisite.

There's also a payoff for your edge instincts: Ollama's model store is **content-addressed and deduplicated**
— the same quantized weight blob shared by two models is stored once. If you ever managed a model cache on a
storage-constrained device, you'll appreciate the design immediately.

---

## 2.2 The mental model: a model is a manifest over blobs

When you `ollama pull llama3`, nothing called "llama3" is stored as one file. Instead:

```text
~/.ollama/models/
├── manifests/
│   └── registry.ollama.ai/          ← host     (default registry.ollama.ai)
│       └── library/                 ← namespace (default "library")
│           └── llama3/              ← model
│               └── latest           ← tag  — a small JSON manifest (NOT a directory)
└── blobs/
    ├── sha256-<64hex>               ← config blob   (model.ConfigV2 JSON)
    ├── sha256-<64hex>               ← GGUF weights  (application/vnd.ollama.image.model)
    ├── sha256-<64hex>               ← template / system / params / license / messages …
    └── …                            ← content-addressed, deduped, shared across models
```

The `latest` file is a Docker/OCI **v2 manifest**: a small JSON document whose `config` and `layers[]` each
reference a blob by its `sha256:` **digest**. On disk the `:` becomes `-` (a filesystem-safe name). Every
blob is named by the hash of its own contents — so identical content is automatically a single file, shared
by every model that needs it.

> 🧠 **Mental model:** Ollama borrows Docker's storage model wholesale. A "model" is a **manifest** (the
> recipe) over **blobs** (the ingredients), and ingredients are addressed by content hash so they're never
> duplicated. `ollama pull` fetches a manifest, then fetches whichever blobs you don't already have.

The path helpers live in the `manifest/` package. `Path()` (`manifest/paths.go:17`) is the `manifests` root;
`BlobsPath(digest)` (`manifest/paths.go:40`) validates a `sha256:…` digest against a strict regex and turns
it into a `blobs/sha256-…` file path — the `:`→`-` swap is right there at `manifest/paths.go:49`. A name
like `llama3` is expanded to its fully-qualified form (`registry.ollama.ai/library/llama3:latest`) by
`ParseName` (`types/model/name.go:140`), and `Name.Filepath()` (`types/model/name.go:292`) turns that into
the `host/namespace/model/tag` manifest path.

---

## 2.3 Reading the manifest and hydrating a `Model`

The manifest envelope is `Manifest` (`manifest/manifest.go:16`): a `SchemaVersion`, a `MediaType`, a single
`Config Layer`, and a slice of `Layers`. Each `Layer` (`manifest/layer.go:12`) is just
`{ MediaType, Digest, Size, … }` — a typed pointer to one blob. `ParseNamedManifest`
(`manifest/manifest.go:112`) opens the manifest file, JSON-decodes it, and even re-hashes it to know its own
digest.

The content-addressing is enforced when a blob is *written*. `NewLayer` (`manifest/layer.go:26`) streams its
input through `sha256.New()` into a temp file, computes `digest := "sha256:%x"` (`manifest/layer.go:49`), and
then renames the temp file to `BlobsPath(digest)` **only if that blob doesn't already exist** — logging
"using existing layer" vs "creating new layer" (`manifest/layer.go:55`–`:64`). That single conditional is
the dedup that makes shared layers free.

At load time, `GetModel` (`server/images.go:622`) is the join point. It parses the name, reads the manifest,
loads the config blob, and then **switches on each layer's `MediaType`** (`server/images.go:661`) to populate
the in-memory `Model` struct (`server/images.go:63`):

| Layer media type | Populates | Line |
|---|---|---|
| `…image.model` | `m.ModelPath` (the GGUF weights) | `server/images.go:662` |
| `…image.adapter` | `m.AdapterPaths` (LoRA) | `server/images.go:682` |
| `…image.projector` | `m.ProjectorPaths` (vision) | `server/images.go:684` |
| `…image.template` | `m.Template` (the prompt template) | `server/images.go:686` |
| `…image.system` | `m.System` | `server/images.go:698` |
| `…image.params` | `m.Options` | `server/images.go:705` |
| `…image.license` | `m.License` | `server/images.go:726` |

> 📁 So the runtime `Model` is just the manifest's layers, demultiplexed by media type into named fields. The
> weights are one layer; the template is another; the default params are another. They're all separate,
> content-addressed blobs — which is why changing a `SYSTEM` prompt doesn't re-download the weights.

---

## 2.4 Modelfile → manifest

The other direction — `ollama create` — turns a **Modelfile** into a manifest. The Modelfile is parsed by a
rune-by-rune state machine, `ParseFile` (`parser/parser.go:446`), which turns each directive into a
`Command` (`parser/parser.go:395`) — `{ Name, Args }`. `FROM` becomes command name `"model"`; a missing
`FROM` is an error.

Then `Modelfile.CreateRequest` (`parser/parser.go:56`) converts those commands into an `api.CreateRequest`:
local `FROM`/`ADAPTER` files are hashed into a digest map (`digestForFile`, `parser/parser.go:281`, which
computes `"sha256:%x"`), and `TEMPLATE`/`SYSTEM`/`LICENSE`/`MESSAGE` map to request fields. The CLI uploads
the file blobs first, then sends the request referencing them by digest.

Server-side, `CreateHandler` (`server/create.go:50`) validates the request and `createModel`
(`server/create.go:691`) does the assembly. For a GGUF base layer it fills the config from GGUF KV metadata —
`ModelFamily` from `KV().Architecture()`, `ModelType` from `KV().ParameterCount()`, `FileType` from
`KV().FileType()` (`server/create.go:756`–`:760`) — then appends template/system/license/params/messages
layers (each via `manifest.NewLayer`, content-addressed) and finally writes the manifest with
`manifest.WriteManifest` (`server/create.go:857`).

```text
Modelfile ──ParseFile──► []Command ──CreateRequest──► api.CreateRequest (+ uploaded blobs by digest)
                                                            │ POST /api/create
                                                            ▼
                                  CreateHandler ──► createModel ──► NewLayer per piece (dedup)
                                                            │            (weights, template, system, …)
                                                            ▼
                                                     WriteManifest ──► manifests/…/<tag>  (JSON over blobs)
```

> 💡 **Tip:** this is why `ollama create mymodel -f Modelfile` from an existing `FROM llama3` is nearly
> instant and costs almost no disk: the weights blob is already present and shared by digest; `create` only
> writes the few small new blobs (your template/system/params) and a new manifest.

---

## 2.5 GGUF — the container the scheduler weighs

The weights blob is a **GGUF** file: a header, a block of typed key/value **metadata**, then a table of
tensor descriptors, then the raw tensor bytes. Ollama has a pure-Go reader for it (no cgo) in `fs/ggml`.

```text
┌──────────────────────────────────────────────┐
│ magic  "GGUF" = 0x46554747 LE   (ggml.go:546) │
│ version  uint32 (1/2/3)         (gguf.go:48)  │
│ tensor_count : uint64                          │
│ kv_count     : uint64                          │
├──────────────────────────────────────────────┤
│ KV metadata × kv_count          (gguf.go:143) │
│   key:string  type:uint32  value:<typed>      │
│   general.architecture, block_count,          │
│   embedding_length, attention.head_count_kv,  │
│   tokenizer.chat_template, general.alignment  │
├──────────────────────────────────────────────┤
│ tensor infos × tensor_count     (gguf.go:194) │
│   name  n_dims  shape:[]uint64  type  offset  │
├──────────────────────────────────────────────┤
│ ── pad to general.alignment (default 32) ──   │
│ tensor data (raw bytes, offset-addressed)     │
└──────────────────────────────────────────────┘
```

`Decode` (`fs/ggml/ggml.go:573`) reads the 4-byte magic, picks the GGUF container (little- or big-endian),
and decodes. The metadata loop in `gguf.Decode` (`fs/ggml/gguf.go:141`) reads `kv_count` key/value pairs into
a `KV map[string]any`, then reads `tensor_count` tensor descriptors — each with a name, shape, type, and
**offset** — and validates that every tensor's `offset+size` lies within the file.

The KV map (`fs/ggml/ggml.go:33`) exposes typed accessors, and they auto-prefix model-specific keys with the
architecture — so `BlockCount()` actually reads `<arch>.block_count`. The ones the scheduler cares about:

| Accessor | KV key | file:line |
|---|---|---|
| `Architecture()` | `general.architecture` | `fs/ggml/ggml.go:35` |
| `BlockCount()` | `<arch>.block_count` (layer count) | `fs/ggml/ggml.go:56` |
| `EmbeddingLength()` | `<arch>.embedding_length` | `fs/ggml/ggml.go:60` |
| `HeadCountKV()` | `<arch>.attention.head_count_kv` | `fs/ggml/ggml.go:93` |
| `ContextLength()` | `<arch>.context_length` (trained ctx) | `fs/ggml/ggml.go:138` |

These five numbers are exactly the inputs to the VRAM estimate in Chapter 3 — `GraphSize`
(`fs/ggml/ggml.go:609`) pulls `EmbeddingLength`, `HeadCountKV`, `BlockCount`, and friends to predict how big
the model and its KV cache will be. **A model's memory cost is computed from its GGUF metadata, never from
loading it.**

> ⚠️ There are *two* GGUF readers in the tree: the eager `fs/ggml` (`Decode`, used by create/quantize and the
> scheduler's size math) and a newer lazy `fs/gguf` (`Open`, used for capability probing). They parse the
> same container; when you cite an accessor, be clear which package you mean. The scheduler-relevant ones
> (`BlockCount`, `HeadCountKV`) are on `fs/ggml`'s `KV`.

---

## 2.6 Lab 2 — open the store and read the metadata

Make the manifest/blob/GGUF story concrete on your own machine.

```bash
# 1. the on-disk layout
ls ~/.ollama/models/manifests/registry.ollama.ai/library/
cat ~/.ollama/models/manifests/registry.ollama.ai/library/llama3.2/latest | python3 -m json.tool

# 2. the GGUF metadata the scheduler reads — via the API
curl -s http://localhost:11434/api/show -d '{"model":"llama3.2"}' \
  | python3 -c 'import sys,json; d=json.load(sys.stdin); print(json.dumps(d.get("model_info",{}),indent=2)[:1200])'
```

> 🧪 **Record in `labs/lab2-model.md`:** from the manifest, the list of layer `mediaType`s and their
> digests; from `/api/show`, the `*.block_count`, `*.embedding_length`, and `*.attention.head_count_kv`
> values. **Expected:** the manifest is a small JSON with one `…image.model` layer (the big one) plus several
> tiny ones (template/system/params), each a `sha256:` digest that exists as a `blobs/sha256-…` file; and
> `model_info` exposes the exact GGUF KV keys (block count = layers, head_count_kv = KV heads) that Chapter 3
> multiplies to size the KV cache. You've now seen the scheduler's inputs before reading the scheduler.

---

## 2.7 Checkpoint

1. What is a "model" to Ollama, structurally? What are the two kinds of things under `~/.ollama/models`?
2. How does the blob store guarantee that two models sharing a weights file store it only once? Name the
   function and the line that does the dedup.
3. In `GetModel`, how does one manifest become a `Model` with separate `ModelPath`, `Template`, and `System`
   fields?
4. Trace a Modelfile to a manifest: which function parses it, which assembles the layers, which writes the
   manifest?
5. Sketch the GGUF container top to bottom. Which section does the scheduler read, and which does it *not*
   need to load?
6. Name three GGUF KV accessors the scheduler uses to size a model, and what each returns.

> If #1 or #2 is shaky, re-read §2.2–§2.3 — the manifest/blob model recurs every time the book says "the
> model." If #5 or #6 is shaky, re-read §2.5; Chapter 3's memory math is built directly on those KV values.

---

## 🔌 Connect to your past (QCS605 / Hexagon DSP)

The content-addressed blob store is the model-packaging discipline you wish you'd had on the QCS605. Back
then a "model" was a pile of artifacts — a quantized weight file, a graph descriptor, a set of runtime
params — that you versioned by hand and prayed nobody mismatched. Ollama formalizes exactly that pile into a
manifest over content-hashed blobs: the weights, the template, the params are each their own addressable
piece, deduped across models, integrity-checked by hash. And the GGUF metadata is the answer to a question
you asked constantly at the edge: *how big is this thing going to be before I commit VRAM to it?* You used
to read a model's layer count and hidden size out of a config to pre-compute DSP scratch and tensor memory;
`fs/ggml`'s `BlockCount()` and `HeadCountKV()` are the same numbers, read for the same reason — so the
scheduler can budget memory without paying to load. Hold onto those two accessors; in the next chapter you'll
watch them turn into a VRAM estimate and a fit decision.

**Next:** [Chapter 3 — The Scheduler & the Runner Lifecycle ★ →](03-the-scheduler-and-runner-lifecycle.md)
