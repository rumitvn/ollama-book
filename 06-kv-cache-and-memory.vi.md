# Chapter 6 — KV Cache & Memory Management

> **Goal:** Hiểu cấu trúc dữ liệu khiến token *thứ hai* trở nên rẻ — **KV cache** — và thấy kích thước của
> nó rơi ra từ `ctx × layers × kv-heads × head-dim` (đúng công thức mà scheduler đã dùng ở Chương 3). Ta đọc
> interface `Cache`, lifecycle của `Causal` cache (Init → StartForward → Get/Put theo từng layer), và các
> variant xử lý riêng cho sliding-window, chunked, encoder, và recurrent attention. Grounded trong
> `ollama/ollama` tại **`v0.30.8`** (`12e0437`).

---

## 6.1 Vì sao quan trọng

Một transformer sinh token N phải attend tới toàn bộ N−1 token trước nó. Làm ngây thơ thì để sinh một câu trả
lời dài 1000 token, mỗi bước lại phải tính lại key và value cho toàn bộ prefix — công việc bậc hai, không xài
được. **KV cache** là cách chữa: tính K và V của mỗi token đúng một lần, lưu lại, và ở bước kế tiếp chỉ tính
K/V cho *một* token mới rồi attend ngược lại phần history đã lưu. Nó biến việc sinh token từ bậc hai thành
tuyến tính, và đó là lý do duy nhất khiến streaming chạy đều đặn thay vì nghẽn lại.

Nhưng cache không miễn phí — nó là thứ *kia* đang ngốn VRAM của bạn, song song với weights. Và kích thước của
nó chính là cái mà scheduler phải đoán ở Chương 3 để quyết định model có vừa hay không. Vậy nên chương này
khép vòng lại: con số `ctx × layers × kv-heads` mà `PredictServerVRAM` nhân lên chính là kích thước của các
buffer ta cấp phát ở đây.

> 🧠 **Mental model:** KV cache đánh đổi **memory lấy time** — lưu key và value của mọi token để không bao giờ
> phải tính lại. Nó là một scratchpad theo từng layer, kích thước cố định lúc load bởi context length bạn
> chọn. Context lớn hơn = cache lớn hơn tuyến tính = lý do `num_ctx` xuất hiện trong mọi ước lượng VRAM.

---

## 6.2 Công thức kích thước (cú callback từ Chương 3)

Phần dự đoán VRAM của scheduler đã ghi rõ chi phí cache đến từng chi tiết — `llm/llama_server.go:2480`:

```go
// KV cache: 2 (K+V) * layers * kv_heads * head_dim * context * 2 bytes (f16)
layers  := f.KV().BlockCount()
kvHeads := f.KV().HeadCountKVMin()
headDim := f.KV().EmbeddingLength() / f.KV().HeadCountMax()
kvCache := 2 * layers * kvHeads * headDim * uint64(numCtx) * 2
```

Đọc từng thừa số: **2** cho K *và* V; **layers** vì mỗi transformer block có cache riêng; **kv_heads ×
head_dim** cho kích thước của vector key (và value) của một token; **context** cho số token bạn giữ lại; **2
bytes** cho f16. Đó đúng là mấy accessor GGUF từ Chương 2 — `BlockCount`, `HeadCountKV`, `EmbeddingLength` —
và đó là lý do scheduler tính được kích thước cache mà chẳng cần load gì.

> 💡 **Tip:** công thức này là cách tính nhẩm cho câu "context dài hơn có vừa không?" Gấp đôi `num_ctx` thì KV
> cache gấp đôi — *tuyến tính*, không phải phần compute bậc hai mà nó tiết kiệm được. Trên một thiết bị chật
> memory, context length là cái núm chỉnh VRAM trực tiếp nhất bạn có, và giờ bạn tính được chi phí của nó
> trong đầu.

---

## 6.3 Interface `Cache`

Mỗi model nói chuyện với cache của nó qua đúng một interface, `Cache` (`kvcache/cache.go:15`). Các method
đáng chú ý, theo từng dòng:

| Method | Line | Role |
|---|---|---|
| `Init(backend, dtype, maxSequences, capacity, maxBatch)` | `:52` | cấp phát các cell; `capacity` = số entry **trên mỗi sequence** |
| `StartForward(ctx, batch, reserve)` | `:61` | gán token của batch này vào cell, dựng mask |
| `SetLayer(layer)` | `:19` | chọn buffer của layer nào mà `Get`/`Put` chạm vào |
| `Get(ctx) (K, V, mask)` | `:25` | phần history K/V đã lưu + attention mask |
| `Put(ctx, key, value)` | `:31` | ghi K/V mới của batch này vào cache |
| `CopyPrefix(src, dst, len)` | `:64` | fork một prompt prefix dùng chung sang sequence khác |
| `Remove(seq, begin, end)` | `:76` | bỏ đi một range (và re-base lại position qua RoPE shift) |

Interface được thiết kế nhỏ có chủ đích. Bất kể model dùng attention variant nào, code của model chỉ gọi
`SetLayer` → `Get` → (tính attention) → `Put`, và phần cài đặt cache lo phần còn lại.

---

## 6.4 Lifecycle của causal cache

Cài đặt mặc định là `Causal` (`kvcache/causal.go:20`), cache đánh index theo position cho attention
trái-sang-phải thông thường. Lifecycle của nó:

**Init** (`kvcache/causal.go:130`) tính tổng số cell — `cacheSize = maxSequences × capacity` (`:171`) cho
causal thuần — và cấp phát mảng cell. Một "cell" là một slot giữ `{ position, which-sequences }`.

**StartForward** (`kvcache/causal.go:198`) chạy một lần mỗi decode step: nó tìm các cell trống cho token của
batch (`findLocs`), cập nhật range cell theo từng sequence, và dựng **mask** attention.

**buildMask** (`kvcache/causal.go:362`) là nơi *luật* attention thực sự nằm. Nó tạo ra một mask `history ×
batch` và set `-∞` (nghĩa là "không được attend") cho bất kỳ cell nào là: một sequence khác, một position ở
*tương lai* (`pos > curPos` — đó là luật causal), nằm ngoài sliding window, hoặc trước một chunk boundary.
Một function duy nhất, cả bốn hình dạng attention.

**Get / Put** (`kvcache/causal.go:411` / `:449`) đọc và ghi theo từng layer. Các buffer được **cấp phát lười
ở lần `Put` đầu tiên của mỗi layer** (`kvcache/causal.go:464`):

```go
c.keys[c.curLayer] = c.ctxs[c.curLayer].Zeros(c.DType, kHeadDim, numKVHeads, len(c.cells))
```

Nó đây, ngay trong code: key buffer của mỗi layer là `kHeadDim × numKVHeads × cacheSize` — chính là số hạng
theo-layer của công thức §6.2. Nhân với `2` (một value buffer tương ứng) và với số layer là bạn dựng lại được
toàn bộ kích thước KV-cache.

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

## 6.5 Các variant — cùng interface, khác hình dạng memory

Không phải model nào cũng cần một causal cache đầy đủ, và mỗi variant là một tối ưu memory mang màu sắc của
edge:

- **Sliding-window (SWA)** — `NewSWACache(windowSize, …)` (`kvcache/causal.go:99`). Model chỉ attend tới
  `windowSize` token gần nhất, nên cache có thể *nhỏ hơn nhiều* so với context: `Init` tính kích thước là
  `maxSequences × swaMemorySize + maxBatch` (`kvcache/causal.go:173`) thay vì cả context. Gemma và đồng bọn
  dùng cách này để giữ KV memory phẳng khi context lớn dần.
- **Chunked attention** — `NewChunkedAttentionCache(chunkSize, …)` (`kvcache/causal.go:120`). Attention bị
  chia thành từng chunk; mask zero hóa mọi thứ trước điểm bắt đầu của chunk hiện tại.
- **Encoder cache** — `EncoderCache` (`kvcache/encoder.go:16`). Cho cross-attention trên token của một ảnh:
  *không* phụ thuộc position, single-sequence, không có causal mask — bạn luôn attend tới toàn bộ ảnh đã
  encode.
- **Recurrent cache** — `Recurrent` (`kvcache/recurrent.go:42`). Cho các model kiểu Mamba/RWKV: thay vì một
  history K/V lớn dần, nó giữ một **conv state** và **recurrent state** kích thước cố định theo từng sequence,
  cùng với checkpoint để restore prefix. Memory hằng số bất kể context — đối cực về cấu trúc so với causal
  cache.
- **Wrapper cache** — `WrapperCache` (`kvcache/wrapper.go:12`). Ghép nhiều sub-cache (ví dụ một encoder cache
  *và* một decoder cache) sau đúng một interface `Cache`, dispatch theo loại layer.

> 🧠 **Mental model:** interface `Cache` là một *ô cắm chiến lược cho hình dạng memory.* Full causal giữ tất
> cả (tốn memory nhất, đơn giản nhất). Sliding-window giữ một window (memory phẳng khi context dài). Recurrent
> giữ một state cố định (memory hằng số). Encoder giữ một ảnh. Mỗi cái là cùng contract `Get`/`Put` trên một
> policy cấp phát khác nhau — đúng kiểu may đo memory theo workload mà bạn từng làm bằng tay ở edge.

---

## 6.6 Lab 6 — làm KV cache hiện rõ trong budget VRAM của bạn

Dùng context length để lay chuyển KV cache và xem memory footprint đổi theo.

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

> 🧪 **Record in `labs/lab6-kvcache.md`:** con số SIZE từ `ollama ps` ở `num_ctx` 512 so với 8192, và số byte
> KV-cache bạn tự tính từ công thức. **Expected:** kích thước báo về tăng lên khi bạn nâng `num_ctx`, và mức
> tăng bám theo công thức `2 × layers × kv_heads × head_dim × ctx × 2` từ §6.2 — cùng phép tính mà scheduler
> đã chạy ở Chương 3 để quyết định placement. Giờ bạn đã nối được một cái núm ở phía user (`num_ctx`) với một
> lần cấp phát buffer ở mức source (`causal.go:464`) thông qua đúng một công thức.

---

## 6.7 Checkpoint

1. KV cache giải quyết vấn đề gì, và nó biến việc sinh token bậc hai thành độ phức tạp nào?
2. Viết công thức kích thước KV-cache và giải thích từng thừa số. Những accessor GGUF nào ở Chương 2 cung cấp
   các con số đó?
3. Đi qua lifecycle của `Causal`: `Init` cấp phát gì, `StartForward` làm gì mỗi bước, và các buffer theo-layer
   thực sự được cấp phát lúc nào?
4. *Luật* attention (causal, sliding-window, chunk) nằm ở đâu, và được diễn đạt như thế nào?
5. So sánh sliding-window, encoder, và recurrent cache theo hành vi memory khi context lớn dần.
6. Bạn nâng `num_ctx` từ 2k lên 16k và model không còn vừa GPU nữa. Dùng §6.2, giải thích vì sao — và nói xem
   function nào ở Chương 3 hẳn đã từ chối placement đó.

> Nếu câu #2 còn mờ, đọc lại §6.2 — công thức đó là cây cầu nối chương này với scheduler. Nếu câu #5 còn mờ,
> đọc lại §6.5; chính hình dạng memory của các variant là lý do vài model giữ context dài rẻ mà số khác thì
> không.

---

## 🔌 Connect to your past (QCS605 / Hexagon DSP)

KV cache chính là việc quản lý working-set mà bạn làm liên tục ở edge, được đặt cho một cái tên. Trên QCS605,
cả cuộc chơi là: cái gì tôi giữ resident trong fast memory, cái gì tôi tính lại, và budget scratch của tôi
scale theo sequence length ra sao? Causal cache là câu trả lời "giữ resident tất cả" — nhanh nhưng ngốn
memory, lựa chọn bạn đưa ra khi TCM của DSP còn dư dả so với model. Sliding-window attention là câu trả lời
"giữ một window, evict phần còn lại" — đúng kỷ luật ring-buffer mà bạn sẽ với tới khi memory là ràng buộc
chặt nhất và chỉ context gần đây mới đáng kể. Còn recurrent cache — state hằng số bất kể sequence length — là
lý tưởng streaming-DSP mà bạn luôn mong có từ một transformer nhưng hiếm khi được. Công thức §6.2 là bảng
tính bạn giữ sẵn trong đầu: layers × heads × head-dim × context, nhân hai cho K và V, nhân element size.
Ollama chỉ làm cho bảng tính đó chạy được, và cột thẳng nó vào quyết định fit của scheduler. Kế tiếp ta lần
theo budget memory xuống tận phần cứng — Ollama tìm accelerator của bạn ra sao và quyết định cái gì chạy trên
đó.

**Next:** [Chapter 7 — Hardware Discovery & GPU/Accelerator Offload →](07-hardware-discovery-and-gpu-offload.md)
</content>
</invoke>
