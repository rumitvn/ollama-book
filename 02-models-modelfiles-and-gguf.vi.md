# Chapter 2 — Models: Modelfiles, Manifests, Blobs & GGUF

> **Goal:** Chốt lại một "model" với Ollama thực chất *là gì* — không phải một file, mà là một **manifest**
> nhỏ kiểu OCI trỏ tới các **blob** đánh địa chỉ theo nội dung, được lắp ráp từ một **Modelfile**, với phần
> weights nằm trong một container **GGUF** mà về sau scheduler dựa vào KV metadata của nó để cân đo. Ta đọc
> parser của Modelfile, layout trên đĩa dưới `~/.ollama/models`, và cái GGUF reader. Grounded in `ollama/ollama` at **`v0.30.8`**
> (`12e0437`).

---

## 2.1 Vì sao quan trọng

Scheduler ở Chương 3 ra những quyết định sinh tử (đúng hơn là fit-hay-evict) về một model *trước khi bất kỳ
inference nào chạy*. Muốn làm được vậy, nó phải biết hình dạng của model — bao nhiêu layer, embedding rộng
cỡ nào, bao nhiêu KV head — mà không nạp weights vào VRAM. Tất cả những thông tin đó đến từ model artifact:
GGUF metadata và cái manifest tham chiếu tới nó. Nên trước khi đọc được scheduler, bạn phải biết chính xác nó
đang đọc *cái gì*. Chương này chính là phần tiền đề đó.

Còn có một phần thưởng cho bản năng edge của bạn: model store của Ollama **đánh địa chỉ theo nội dung và
dedup** — cùng một blob weights đã quantize được hai model dùng chung thì chỉ lưu một lần. Nếu bạn từng quản
lý một model cache trên thiết bị chật chội về storage, bạn sẽ thấy thiết kế này hợp lý ngay lập tức.

---

## 2.2 Mental model: một model là một manifest phủ trên các blob

Khi bạn `ollama pull llama3`, chẳng có thứ nào tên "llama3" được lưu thành một file duy nhất. Thay vào đó:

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

File `latest` là một **v2 manifest** kiểu Docker/OCI: một tài liệu JSON nhỏ mà `config` và `layers[]` của nó
mỗi cái tham chiếu một blob qua `sha256:` **digest** của blob đó. Trên đĩa, dấu `:` được đổi thành `-` (một
cái tên an toàn với filesystem). Mỗi blob được đặt tên theo hash của chính nội dung nó — nên nội dung giống
nhau thì tự động là một file duy nhất, dùng chung bởi mọi model cần tới nó.

> 🧠 **Mental model:** Ollama mượn nguyên xi storage model của Docker. Một "model" là một **manifest** (công
> thức) phủ trên các **blob** (nguyên liệu), và nguyên liệu được đánh địa chỉ theo content hash nên không bao
> giờ bị trùng lặp. `ollama pull` kéo về một manifest, rồi kéo về những blob nào bạn chưa có.

Đám path helper nằm trong package `manifest/`. `Path()` (`manifest/paths.go:17`) là gốc `manifests`;
`BlobsPath(digest)` (`manifest/paths.go:40`) kiểm tra một `sha256:…` digest theo một regex chặt rồi biến nó
thành đường dẫn file `blobs/sha256-…` — chỗ đổi `:`→`-` nằm ngay ở `manifest/paths.go:49`. Một cái tên như
`llama3` được mở rộng thành dạng đầy đủ (`registry.ollama.ai/library/llama3:latest`) bởi `ParseName`
(`types/model/name.go:140`), và `Name.Filepath()` (`types/model/name.go:292`) biến nó thành đường dẫn
manifest kiểu `host/namespace/model/tag`.

---

## 2.3 Đọc manifest và hydrate một `Model`

Cái vỏ của manifest là `Manifest` (`manifest/manifest.go:16`): một `SchemaVersion`, một `MediaType`, đúng một
`Config Layer`, và một slice các `Layers`. Mỗi `Layer` (`manifest/layer.go:12`) chỉ là
`{ MediaType, Digest, Size, … }` — một con trỏ có kiểu trỏ tới một blob. `ParseNamedManifest`
(`manifest/manifest.go:112`) mở file manifest, JSON-decode nó, và thậm chí re-hash lại để biết digest của
chính nó.

Việc content-addressing được ép buộc lúc một blob *được ghi*. `NewLayer` (`manifest/layer.go:26`) stream
input của nó qua `sha256.New()` vào một temp file, tính `digest := "sha256:%x"` (`manifest/layer.go:49`), rồi
rename temp file thành `BlobsPath(digest)` **chỉ khi blob đó chưa tồn tại** — log ra "using existing layer"
so với "creating new layer" (`manifest/layer.go:55`–`:64`). Đúng một câu điều kiện đó chính là phần dedup
khiến việc chia sẻ layer là miễn phí.

Lúc load, `GetModel` (`server/images.go:622`) là điểm nối. Nó parse cái tên, đọc manifest, load config blob,
rồi **switch trên `MediaType` của từng layer** (`server/images.go:661`) để điền vào struct `Model` trong bộ
nhớ (`server/images.go:63`):

| Layer media type | Populates | Line |
|---|---|---|
| `…image.model` | `m.ModelPath` (the GGUF weights) | `server/images.go:662` |
| `…image.adapter` | `m.AdapterPaths` (LoRA) | `server/images.go:682` |
| `…image.projector` | `m.ProjectorPaths` (vision) | `server/images.go:684` |
| `…image.template` | `m.Template` (the prompt template) | `server/images.go:686` |
| `…image.system` | `m.System` | `server/images.go:698` |
| `…image.params` | `m.Options` | `server/images.go:705` |
| `…image.license` | `m.License` | `server/images.go:726` |

> 📁 Vậy cái `Model` lúc runtime chỉ là đám layer của manifest, được demux theo media type vào các field có
> tên. Weights là một layer; template là một layer khác; default params lại là một layer nữa. Tất cả đều là
> những blob riêng biệt, đánh địa chỉ theo nội dung — đó là lý do đổi một `SYSTEM` prompt không kéo lại
> weights.

---

## 2.4 Modelfile → manifest

Chiều ngược lại — `ollama create` — biến một **Modelfile** thành một manifest. Modelfile được parse bởi một
state machine chạy rune-theo-rune, `ParseFile` (`parser/parser.go:446`), biến mỗi directive thành một
`Command` (`parser/parser.go:395`) — `{ Name, Args }`. `FROM` trở thành command name `"model"`; thiếu `FROM`
là một lỗi.

Rồi `Modelfile.CreateRequest` (`parser/parser.go:56`) chuyển đám command đó thành một `api.CreateRequest`:
các file `FROM`/`ADAPTER` local được hash vào một digest map (`digestForFile`, `parser/parser.go:281`, chỗ
tính `"sha256:%x"`), còn `TEMPLATE`/`SYSTEM`/`LICENSE`/`MESSAGE` map sang các request field. CLI upload các
file blob trước, rồi gửi request tham chiếu chúng theo digest.

Phía server, `CreateHandler` (`server/create.go:50`) validate request và `createModel`
(`server/create.go:691`) lo phần lắp ráp. Với một GGUF base layer, nó điền config từ GGUF KV metadata —
`ModelFamily` từ `KV().Architecture()`, `ModelType` từ `KV().ParameterCount()`, `FileType` từ
`KV().FileType()` (`server/create.go:756`–`:760`) — rồi append các layer template/system/license/params/messages
(mỗi cái qua `manifest.NewLayer`, đánh địa chỉ theo nội dung) và cuối cùng ghi manifest bằng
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

> 💡 **Tip:** đây là lý do `ollama create mymodel -f Modelfile` từ một `FROM llama3` có sẵn thì gần như tức
> thì và tốn gần như không đĩa: blob weights đã có sẵn và được chia sẻ theo digest; `create` chỉ ghi vài blob
> mới nho nhỏ (template/system/params của bạn) và một manifest mới.

---

## 2.5 GGUF — cái container mà scheduler cân đo

Blob weights là một file **GGUF**: một header, một khối **metadata** key/value có kiểu, rồi một bảng các
tensor descriptor, rồi phần raw tensor bytes. Ollama có một reader thuần Go cho nó (không cgo) trong
`fs/ggml`.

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

`Decode` (`fs/ggml/ggml.go:573`) đọc 4 byte magic, chọn container GGUF (little- hay big-endian), rồi decode.
Vòng lặp metadata trong `gguf.Decode` (`fs/ggml/gguf.go:141`) đọc `kv_count` cặp key/value vào một
`KV map[string]any`, rồi đọc `tensor_count` tensor descriptor — mỗi cái có một name, shape, type, và
**offset** — và validate rằng `offset+size` của mọi tensor đều nằm trong file.

Cái KV map (`fs/ggml/ggml.go:33`) phơi ra các accessor có kiểu, và chúng tự động prefix các key riêng theo
model bằng architecture — nên `BlockCount()` thực ra đọc `<arch>.block_count`. Những cái mà scheduler quan
tâm:

| Accessor | KV key | file:line |
|---|---|---|
| `Architecture()` | `general.architecture` | `fs/ggml/ggml.go:35` |
| `BlockCount()` | `<arch>.block_count` (layer count) | `fs/ggml/ggml.go:56` |
| `EmbeddingLength()` | `<arch>.embedding_length` | `fs/ggml/ggml.go:60` |
| `HeadCountKV()` | `<arch>.attention.head_count_kv` | `fs/ggml/ggml.go:93` |
| `ContextLength()` | `<arch>.context_length` (trained ctx) | `fs/ggml/ggml.go:138` |

Năm con số này đúng là input cho phần ước lượng VRAM ở Chương 3 — `GraphSize`
(`fs/ggml/ggml.go:609`) kéo `EmbeddingLength`, `HeadCountKV`, `BlockCount`, và mấy anh em để dự đoán model và
KV cache của nó sẽ to cỡ nào. **Chi phí memory của một model được tính từ GGUF metadata của nó, không bao giờ
từ việc nạp nó lên.**

> ⚠️ Trong cây source có *hai* GGUF reader: cái eager `fs/ggml` (`Decode`, dùng bởi create/quantize và phần
> tính size của scheduler) và một cái lazy mới hơn `fs/gguf` (`Open`, dùng để probe capability). Chúng parse
> cùng một container; khi bạn trích một accessor, hãy nói rõ ý bạn là package nào. Mấy cái liên quan tới
> scheduler (`BlockCount`, `HeadCountKV`) nằm trên `KV` của `fs/ggml`.

---

## 2.6 Lab 2 — mở store và đọc metadata

Làm cho câu chuyện manifest/blob/GGUF thành cụ thể trên máy của chính bạn.

```bash
# 1. the on-disk layout
ls ~/.ollama/models/manifests/registry.ollama.ai/library/
cat ~/.ollama/models/manifests/registry.ollama.ai/library/llama3.2/latest | python3 -m json.tool

# 2. the GGUF metadata the scheduler reads — via the API
curl -s http://localhost:11434/api/show -d '{"model":"llama3.2"}' \
  | python3 -c 'import sys,json; d=json.load(sys.stdin); print(json.dumps(d.get("model_info",{}),indent=2)[:1200])'
```

> 🧪 **Record in `labs/lab2-model.md`:** từ manifest, danh sách các `mediaType` của layer cùng digest của
> chúng; từ `/api/show`, các giá trị `*.block_count`, `*.embedding_length`, và `*.attention.head_count_kv`.
> **Expected:** manifest là một JSON nhỏ với một layer `…image.model` (cái to) cộng vài cái tí hon
> (template/system/params), mỗi cái là một `sha256:` digest tồn tại dưới dạng một file `blobs/sha256-…`; và
> `model_info` phơi ra đúng các GGUF KV key (block count = layers, head_count_kv = KV heads) mà Chương 3 nhân
> lên để tính size của KV cache. Giờ bạn đã thấy input của scheduler trước cả khi đọc scheduler.

---

## 2.7 Checkpoint

1. Về mặt cấu trúc, một "model" với Ollama là gì? Hai loại thứ dưới `~/.ollama/models` là gì?
2. Blob store đảm bảo hai model dùng chung một file weights chỉ lưu nó một lần bằng cách nào? Kể tên function
   và dòng làm phần dedup.
3. Trong `GetModel`, một manifest trở thành một `Model` với các field `ModelPath`, `Template`, và `System`
   riêng biệt như thế nào?
4. Truy vết một Modelfile tới một manifest: function nào parse nó, cái nào lắp ráp các layer, cái nào ghi
   manifest?
5. Phác họa container GGUF từ trên xuống dưới. Scheduler đọc section nào, và section nào nó *không* cần nạp?
6. Kể tên ba GGUF KV accessor mà scheduler dùng để tính size một model, và mỗi cái trả về gì.

> If #1 or #2 is shaky, re-read §2.2–§2.3 — mô hình manifest/blob lặp lại mỗi lần cuốn sách nói "the model".
> If #5 or #6 is shaky, re-read §2.5; phần tính memory của Chương 3 dựng thẳng trên các giá trị KV đó.

---

## 🔌 Connect to your past (QCS605 / Hexagon DSP)

Cái content-addressed blob store chính là thứ kỷ luật đóng gói model mà bạn ước gì đã có hồi làm QCS605. Hồi
đó một "model" là một đống artifact — một file weights đã quantize, một graph descriptor, một mớ runtime
params — mà bạn versioning bằng tay và cầu cho không ai làm lệch. Ollama hình thức hóa đúng cái đống đó thành
một manifest phủ trên các blob content-hashed: weights, template, params — mỗi cái là một mảnh có địa chỉ
riêng, dedup xuyên các model, được kiểm toàn vẹn bằng hash. Còn GGUF metadata là câu trả lời cho một câu hỏi
bạn hỏi suốt ở edge: *cái này sẽ to cỡ nào trước khi tôi commit VRAM cho nó?* Bạn từng đọc layer count và
hidden size của một model ra khỏi một config để tính trước DSP scratch và tensor memory; `BlockCount()` và
`HeadCountKV()` của `fs/ggml` là đúng những con số đó, đọc vì đúng lý do đó — để scheduler có thể budget
memory mà không phải trả giá bằng việc nạp. Giữ chặt lấy hai accessor đó; ở chương sau bạn sẽ thấy chúng biến
thành một ước lượng VRAM và một quyết định fit.

**Next:** [Chapter 3 — The Scheduler & the Runner Lifecycle ★ →](03-the-scheduler-and-runner-lifecycle.md)
