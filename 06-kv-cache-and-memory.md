# Chapter 6 — KV Cache & Memory Management

> **Goal:** Understand the data structure that makes the *second* token cheap — the **KV cache** — and watch
> its size fall out of `ctx × layers × kv-heads × head-dim` (the exact formula the scheduler used in Chapter
> 3). We read the `Cache` interface, the `Causal` cache lifecycle (Init → StartForward → Get/Put per layer),
> and the variants that special-case sliding-window, chunked, encoder, and recurrent attention. Grounded in
> `ollama/ollama` at **`v0.30.8`** (`12e0437`).

---

## 6.1 Why it matters

A transformer generating token N attends to all N−1 tokens before it. Done naively, generating a
1000-token reply would recompute the keys and values for the entire prefix at *every* step — quadratic work,
unusable. The **KV cache** is the fix: compute each token's K and V once, store them, and at the next step
only compute K/V for the *one* new token and attend against the stored history. That turns generation from
quadratic to linear, and it's the single reason streaming feels steady instead of grinding to a halt.

But the cache isn't free — it's the *other* thing eating your VRAM, alongside the weights. And its size is
exactly what the scheduler had to predict in Chapter 3 to decide if a model fit. So this chapter closes the
loop: the `ctx × layers × kv-heads` number that `PredictServerVRAM` multiplied is the size of the buffers we
allocate here.

> 🧠 **Mental model:** the KV cache trades **memory for time** — store every token's keys and values so you
> never recompute them. It's a per-layer scratchpad whose size is fixed at load time by the context length
> you chose. Bigger context = linearly bigger cache = the reason `num_ctx` shows up in every VRAM estimate.

---

## 6.2 The size formula (the Chapter 3 callback)

The scheduler's VRAM prediction spelled out the cache cost exactly — `llm/llama_server.go:2480`:

```go
// KV cache: 2 (K+V) * layers * kv_heads * head_dim * context * 2 bytes (f16)
layers  := f.KV().BlockCount()
kvHeads := f.KV().HeadCountKVMin()
headDim := f.KV().EmbeddingLength() / f.KV().HeadCountMax()
kvCache := 2 * layers * kvHeads * headDim * uint64(numCtx) * 2
```

Read the factors: **2** for K *and* V; **layers** because every transformer block has its own cache;
**kv_heads × head_dim** for the size of one token's key (and value) vector; **context** for how many tokens
you keep; **2 bytes** for f16. Those are exactly the GGUF accessors from Chapter 2 — `BlockCount`,
`HeadCountKV`, `EmbeddingLength` — which is why the scheduler can size the cache without loading a thing.

> 💡 **Tip:** this formula is your back-of-envelope for "will a longer context fit?" Double `num_ctx` and the
> KV cache doubles — *linearly*, not the quadratic compute it saves. On a memory-tight device, context length
> is the most direct VRAM knob you have, and now you can compute its cost in your head.

---

## 6.3 The `Cache` interface

Every model talks to its cache through one interface, `Cache` (`kvcache/cache.go:15`). The methods that
matter, by line:

| Method | Line | Role |
|---|---|---|
| `Init(backend, dtype, maxSequences, capacity, maxBatch)` | `:52` | allocate the cells; `capacity` = entries **per sequence** |
| `StartForward(ctx, batch, reserve)` | `:61` | assign this batch's tokens to cells, build the mask |
| `SetLayer(layer)` | `:19` | select which layer's buffers `Get`/`Put` touch |
| `Get(ctx) (K, V, mask)` | `:25` | the stored K/V history + the attention mask |
| `Put(ctx, key, value)` | `:31` | write this batch's new K/V into the cache |
| `CopyPrefix(src, dst, len)` | `:64` | fork a shared prompt prefix to another sequence |
| `Remove(seq, begin, end)` | `:76` | drop a range (and re-base positions via RoPE shift) |

The interface is deliberately small. Whatever attention variant a model uses, the model code just calls
`SetLayer` → `Get` → (compute attention) → `Put`, and the cache implementation handles the rest.

---

## 6.4 The causal cache lifecycle

The default implementation is `Causal` (`kvcache/causal.go:20`), the position-indexed cache for ordinary
left-to-right attention. Its lifecycle:

**Init** (`kvcache/causal.go:130`) computes the total cell count — `cacheSize = maxSequences × capacity`
(`:171`) for plain causal — and allocates the cell array. A "cell" is one slot holding `{ position,
which-sequences }`.

**StartForward** (`kvcache/causal.go:198`) runs once per decode step: it finds free cells for the batch's
tokens (`findLocs`), updates the per-sequence cell ranges, and builds the attention **mask**.

**buildMask** (`kvcache/causal.go:362`) is where the attention *rules* live. It produces a `history × batch`
mask and sets `-∞` (i.e. "can't attend") for any cell that is: a different sequence, a *future* position
(`pos > curPos` — that's the causal rule), outside a sliding window, or before a chunk boundary. One function,
all four attention shapes.

**Get / Put** (`kvcache/causal.go:411` / `:449`) read and write per layer. The buffers are **lazily allocated
on first `Put` per layer** (`kvcache/causal.go:464`):

```go
c.keys[c.curLayer] = c.ctxs[c.curLayer].Zeros(c.DType, kHeadDim, numKVHeads, len(c.cells))
```

There it is in code: each layer's key buffer is `kHeadDim × numKVHeads × cacheSize` — the per-layer term of
the §6.2 formula. Multiply by `2` (a matching value buffer) and by the layer count and you've reconstructed
the whole KV-cache size.

```text
 cells[]:  [pos=5,seq{0}][pos=6,seq{0}] … [empty]      ← cacheSize = maxSequences × capacity
                 ▲ curLoc selects this batch's slots
 per layer L (lazy on first Put):
   keys[L]   = Zeros(DType, headDim, kvHeads, cacheSize)   ← SetRows(key,   curLoc)
   values[L] = Zeros(DType, headDim, kvHeads, cacheSize)   ← SetRows(value, curLoc)
 Get(L): view keys[L]/values[L] over the active range  +  mask (history × batch)
   mask = -∞ for: other seq | future(pos>cur) | < chunk start | < cur − window
 total ≈ 2(K+V) × layers × cacheSize × kvHeads × headDim × sizeof(DType)
```

---

## 6.5 The variants — same interface, different memory shapes

Not every model wants a full causal cache, and each variant is a memory optimization with an edge flavor:

- **Sliding-window (SWA)** — `NewSWACache(windowSize, …)` (`kvcache/causal.go:99`). The model only attends to
  the last `windowSize` tokens, so the cache can be *much smaller* than the context: `Init` sizes it as
  `maxSequences × swaMemorySize + maxBatch` (`kvcache/causal.go:173`) instead of the full context. Gemma and
  friends use this to keep KV memory flat as context grows.
- **Chunked attention** — `NewChunkedAttentionCache(chunkSize, …)` (`kvcache/causal.go:120`). Attention is
  blocked into chunks; the mask zeroes everything before the current chunk's start.
- **Encoder cache** — `EncoderCache` (`kvcache/encoder.go:16`). For cross-attention over an image's tokens:
  position-*independent*, single-sequence, no causal mask — you attend to all of the encoded image, always.
- **Recurrent cache** — `Recurrent` (`kvcache/recurrent.go:42`). For Mamba/RWKV-style models: instead of a
  growing K/V history it holds a fixed-size **conv state** and **recurrent state** per sequence, with
  checkpoints for prefix restore. Constant memory regardless of context — the structural opposite of the
  causal cache.
- **Wrapper cache** — `WrapperCache` (`kvcache/wrapper.go:12`). Multiplexes several sub-caches (e.g. an
  encoder cache *and* a decoder cache) behind the one `Cache` interface, dispatching by layer type.

> 🧠 **Mental model:** the `Cache` interface is a *memory-shape strategy slot.* Full causal keeps everything
> (most memory, simplest). Sliding-window keeps a window (flat memory in long context). Recurrent keeps a
> fixed state (constant memory). Encoder keeps one image. Each is the same `Get`/`Put` contract over a
> different allocation policy — exactly the kind of per-workload memory tailoring you did by hand at the edge.

---

## 6.6 Lab 6 — make the KV cache visible in your VRAM budget

Use context length to move the KV cache and watch the memory footprint change.

```bash
# 1. small context
curl -s http://localhost:11434/api/generate \
  -d '{"model":"llama3.2","prompt":"hi","options":{"num_ctx":512},"keep_alive":"2m"}' >/dev/null
ollama ps        # note SIZE and the processor split (GPU%/CPU%)

# 2. large context — same model, much bigger KV cache
curl -s http://localhost:11434/api/generate \
  -d '{"model":"llama3.2","prompt":"hi","options":{"num_ctx":8192},"keep_alive":"2m"}' >/dev/null
ollama ps        # SIZE grew; the delta is (mostly) KV cache

# 3. compute the expected delta yourself from /api/show metadata
curl -s http://localhost:11434/api/show -d '{"model":"llama3.2"}' \
  | python3 -c 'import sys,json;d=json.load(sys.stdin)["model_info"];\
L=[v for k,v in d.items() if k.endswith("block_count")][0];\
H=[v for k,v in d.items() if k.endswith("head_count_kv")][0];\
E=[v for k,v in d.items() if k.endswith("embedding_length")][0];\
hc=[v for k,v in d.items() if k.endswith("head_count")][0];\
print("KV bytes for ctx 8192 ≈", 2*L*H*(E//hc)*8192*2)'
```

> 🧪 **Record in `labs/lab6-kvcache.md`:** the `ollama ps` SIZE at `num_ctx` 512 vs 8192, and your computed
> KV-cache bytes from the formula. **Expected:** the reported size grows when you raise `num_ctx`, and the
> growth tracks the `2 × layers × kv_heads × head_dim × ctx × 2` formula from §6.2 — the same arithmetic the
> scheduler ran in Chapter 3 to decide placement. You've now connected a user-facing knob (`num_ctx`) to a
> source-level buffer allocation (`causal.go:464`) through one formula.

---

## 6.7 Checkpoint

1. What problem does the KV cache solve, and what's the complexity it turns quadratic generation into?
2. Write the KV-cache size formula and explain each factor. Which Chapter 2 GGUF accessors supply the
   numbers?
3. Walk the `Causal` lifecycle: what does `Init` allocate, what does `StartForward` do each step, and when
   are the per-layer buffers actually allocated?
4. Where do the attention *rules* (causal, sliding-window, chunk) live, and how are they expressed?
5. Contrast the sliding-window, encoder, and recurrent caches by their memory behavior as context grows.
6. You raise `num_ctx` from 2k to 16k and the model no longer fits on the GPU. Using §6.2, explain why — and
   say which chapter-3 function would have rejected the placement.

> If #2 is shaky, re-read §6.2 — that formula is the bridge between this chapter and the scheduler. If #5 is
> shaky, re-read §6.5; the variant memory shapes are why some models hold long context cheaply and others
> don't.

---

## 🔌 Connect to your past (QCS605 / Hexagon DSP)

The KV cache is the working-set management you did constantly at the edge, given a name. On the QCS605, the
whole game was: what do I keep resident in fast memory, what do I recompute, and how does my scratch budget
scale with sequence length? The causal cache is the "keep everything resident" answer — fast but
memory-hungry, the choice you made when DSP TCM was plentiful relative to the model. Sliding-window attention
is the "keep a window, evict the rest" answer — exactly the ring-buffer discipline you'd reach for when
memory was the binding constraint and recent context was all that mattered. And the recurrent cache —
constant state regardless of sequence length — is the streaming-DSP ideal you always wanted from a
transformer but rarely got. The §6.2 formula is the spreadsheet you kept in your head: layers × heads ×
head-dim × context, times two for K and V, times the element size. Ollama just made that spreadsheet
executable, and tied it straight to the scheduler's fit decision. Next we follow the memory budget all the
way down to the metal — how Ollama finds your accelerator and decides what runs on it.

**Next:** [Chapter 7 — Hardware Discovery & GPU/Accelerator Offload →](07-hardware-discovery-and-gpu-offload.md)
