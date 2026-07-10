# Chapter 5 — Two Backends: llama.cpp cgo & the Native Go Engine

> **Goal:** Nhìn Ollama ngay giữa lúc đang migration. Trong cây source có *hai* inference engine: cái **production**
> (subprocess `llama-server` của llama.cpp từ Chương 4) và một **native Go ML engine** (`ml/` + `model/`)
> đã dựng xong hoàn chỉnh như một framework nhưng **chưa được wire vào** ở tag này. Ta đọc các interface
> `Backend`/`Tensor` của Go engine, cách nó bind tensor bằng reflection, và một forward pass cụ thể của một model —
> rồi chỉ đúng lý do vì sao nó vẫn nằm im. Grounded trong `ollama/ollama` tại **`v0.30.8`** (`12e0437`).

---

## 5.1 Vì sao quan trọng

Nếu chỉ đọc Chương 4 bạn sẽ kết luận "Ollama chỉ là một lớp wrapper mỏng bọc quanh llama.cpp." Điều đó đúng suốt
nhiều năm và *đến giờ* text model vẫn chạy theo đúng kiểu đó. Nhưng đó chưa phải toàn bộ câu chuyện, và phần còn lại
mới là canh bạc chiến lược thú vị nhất trong repo: Ollama đang tự dựng inference engine **của riêng mình** bằng
pure Go — model architecture, tensor op, KV cache, đủ cả — để rồi cuối cùng thôi phụ thuộc vào subprocess llama.cpp.
Ở `v0.30.8` engine đó đã có mặt, compile được, có model implementation thật… nhưng không chạy được gì cho GGUF text,
vì thiếu đúng một lời gọi registration. Đọc song song hai engine dạy bạn một inference backend *thực chất* là gì,
còn đọc cái seam nối giữa chúng dạy bạn cách một project lớn migrate một component chịu lực mà không cần một ngày
"flag day" nào.

> 🧠 **Mental model:** hai engine, một ý đồ chung. Engine **llama.cpp** là kẻ đương nhiệm — một subprocess C++, với tới
> qua HTTP (Ch 4). Engine **Go** là kẻ thách thức — chạy in-process, interface-driven, với tới qua `ml.Backend`. Kẻ
> đương nhiệm phục vụ mọi text model của bạn hôm nay; kẻ thách thức đã wire lên nhưng đang tắt.

---

## 5.2 Gỡ cái myth "cgo"

Tiêu đề chương ghi "llama.cpp cgo" vì đó là cách hiểu dân gian — nhưng sự thật chính xác ở tag này mới quan trọng.
**Không hề có cgo bridge nào từ Go vào llama.cpp/ggml.** llama.cpp được compile thành executable C/C++ riêng biệt
`ollama-llama-server` (`llama/server/CMakeLists.txt:2`) và với tới như một subprocess (Chương 4). Cái cgo *thật sự*
tồn tại trong cây source là để làm những chuyện hoàn toàn khác: dò hardware (`discover/`), app desktop macOS (`app/`),
và cái **MLX** runner thử nghiệm cho Apple Silicon (`x/mlxrunner/mlx/`). Không cái nào là đường inference của llama.cpp cả.

> 📌 Nếu một tutorial bảo bạn "Ollama gọi llama.cpp qua cgo," nó đang mô tả một Ollama *cũ hơn*. Trước `v0.30`
> project đã dời llama inference ra khỏi Go process và đưa vào subprocess `llama-server`. Cứ trích tên CMake project
> và `LLAMA_CPP_VERSION` (`b9509`) khi bạn muốn chứng minh điều đó.

Vậy cách nói trung thực cho "two backends" là: **một subprocess engine C++ (production)** đối lại **một native Go engine
(đang phát triển)** — chứ không phải cgo đối lại subprocess.

---

## 5.3 Contract của native engine: `Backend`, `Context`, `Tensor`

Go engine được định nghĩa bởi ba interface trong `ml/backend.go`. Chúng là phiên bản in-process tương ứng với đường
biên `LlamaServer`.

- **`Backend`** (`ml/backend.go:16`) — compute backend của một model đã load: `Load`, `Config`, `Get(name) Tensor`
  (lấy một weight theo tên), và `NewContext` (bắt đầu dựng một compute graph).
- **`Context`** (`ml/backend.go:94`) — một scope để dựng graph: `Empty`/`Zeros`/`FromFloats` để tạo tensor,
  `Forward` để schedule một op, `Compute` để chạy graph, `Layer(i)` để scope xuống một layer.
- **`Tensor`** (`ml/backend.go:130`) — bề mặt op: `Mulmat`, `RMSNorm`, `Softmax`, `Rows`,
  `Reshape`/`View`/`Permute`, và một `ScaledDotProductAttention` đã fuse sẵn. Đây là cả một neural-net IR đầy đủ diễn đạt
  bằng các method call Go.

Một backend tự đăng ký theo tên qua `RegisterBackend` (`ml/backend.go:78`), và một model được dựng bởi
`NewBackend` (`ml/backend.go:86`). Và đây là bằng chứng không thể chối cãi cho chuyện "dormant" — `NewBackend` đầy đủ:

```go
func NewBackend(modelPath string, params BackendParams) (Backend, error) {
	if backend, ok := backends["ggml"]; ok {
		return backend(modelPath, params)
	}
	return nil, fmt.Errorf("unsupported backend")
}
```

`NewBackend` tìm một backend đăng ký dưới tên `"ggml"`. **Không có chỗ nào gọi `RegisterBackend("ggml", …)` trong
cây source** — thư mục `ml/backend/ggml/` chỉ chứa source C/C++, không có registration Go nào. Nên `NewBackend`
luôn rơi xuống nhánh `"unsupported backend"`, và `model.New` (`model/model.go:118`, chỗ gọi `NewBackend`) **không có
caller sống** nào trong code non-test. Framework thì hoàn chỉnh; dây đề máy thì chưa cắm.

---

## 5.4 Reflection: tên tensor GGUF bind vào struct field Go bằng cách nào

Ý tưởng đẹp nhất trong Go engine là cách weight của một model được load lên. Bạn không viết
`m.TokenEmbedding = backend.Get("token_embd")` cho từng tensor. Thay vào đó bạn *khai báo* cái mapping bằng một
struct tag rồi để reflection lo phần bind.

Một model là một struct Go mà các field của nó là `ml.Tensor` được tag bằng tên GGUF tương ứng. Từ model `laguna`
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

Khi model được construct, `model.New` (`model/model.go:118`) dựng backend, tìm constructor cho architecture đó
(`modelForArch`, `:166`), rồi `populateFields` (`model/model.go:180`) **duyệt struct bằng reflection**: với mỗi field
`ml.Tensor` nó đọc tag `gguf:"…"`, dựng tên tensor ứng viên (xử lý các prefix layer kiểu `blk.N.` và fallback `alt:`),
rồi gọi `base.Backend().Get(name)` để bind weight thật. Model architecture mới đăng ký một constructor bằng
`model.Register(name, New)` — `laguna` làm chuyện đó ở `model/models/laguna/model.go:441`.

> 🧠 **Mental model:** struct tag *chính là* cái weight map. `gguf:"token_embd"` nghĩa là "điền field này từ
> tensor tên `token_embd`." Reflection biến một mô tả architecture kiểu declarative thành một model đã load —
> không phải wire tay, không gõ sai tên tại chỗ gọi. Đây đúng cái trò mà `encoding/json` của Go dùng, áp lên
> neural-net weight.

---

## 5.5 Một forward pass, viết bằng Go

Khi weight đã bind xong, một forward pass chỉ là các method call trên `ml.Context`/`ml.Tensor`. Điểm vào cấp cao nhất là
`Model.Forward` (`model/models/laguna/model.go:412`): embed các input token, chạy block attention + MLP của từng layer
(chọn đúng KV cache — sliding-window hay causal — cho mỗi layer, chủ đề của Chương 6), áp `OutputNorm` cuối cùng,
rồi project qua `Output` ra logits. Attention của mỗi layer làm đúng vũ điệu quen thuộc — Q/K/V projection, mã hóa vị trí
RoPE, bản thân attention qua `ScaledDotProductAttention` đã fuse, rồi output projection.

So với đường llama.cpp của Chương 4, nơi cả vòng lặp này là C++ mờ đục nằm trong `llama-server` và phía Go chỉ thấy
các SSE frame. **Cùng một phép tính, hai thế giới:** trong subprocess engine nó là một black box bạn POST vào; trong
Go engine nó là các method call `ml.Tensor` bạn đọc được từng dòng. Cái đọc-được đó chính xác là điểm cốt lõi của việc
dựng Go engine — nó biến architecture mới thành code Go thay vì patch C++ upstream.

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

## 5.6 Vì sao hai engine? Câu chuyện migration

Cấu trúc kép này không phải tình cờ hay dead code — nó là một migration đang diễn ra. llama.cpp cho Ollama sự hỗ trợ
ngày-đầu cho hàng trăm model architecture và mọi quantization, đã tôi luyện trên mọi GPU. Nhưng nó là một dependency
C++ ngoại lai với tới qua một đường biên process, khiến việc hỗ trợ architecture mới bị chốt vào upstream và khiến những
feature như kiểm soát memory chi tiết trở nên vụng về. Go engine đổi cái đó lấy toàn quyền kiểm soát: in-process,
debug được, architecture viết bằng Go. Chiến lược là nuôi lớn Go engine phía sau hậu trường — những model thật như
`laguna` và các đường multimodal đã sống ở đó rồi — và chuyển engine theo từng architecture khi bản Go sẵn sàng, mà
không bao giờ làm hỏng đường llama.cpp mà người dùng đang dựa vào. Ở `v0.30.8` cái công tắc cho GGUF text vẫn tắt
(thiếu `RegisterBackend`), đó là lý do `llama3` của bạn vẫn chạy trong subprocess.

> ⚠️ Đây là phần chuyển động nhanh nhất của codebase. Đến lúc bạn re-pin sang một tag mới hơn, Go engine có thể đã
> được wire cho vài architecture rồi. Cái *phương pháp* — đọc `NewBackend` và grep các lời gọi `RegisterBackend` —
> mới là cách bạn biết engine nào thực sự chạy một model cho trước trên phiên bản *của bạn*. Chương 8 biến việc
> re-check chuyện này thành một thói quen.

---

## 5.7 Lab 5 — chứng minh engine nào chạy model của bạn

Xác nhận từ source rằng Go engine đang nằm im, rồi xác nhận từ runtime rằng llama.cpp mới là cái chạy model của bạn.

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

> 🧪 **Record in `labs/lab5-backends.md`:** liệu `RegisterBackend` có bao giờ được *gọi* không (hay chỉ được định nghĩa);
> danh sách các architecture `model/models/` tồn tại trong Go engine; và dòng `ps` chứng minh một process
> `llama-server`/runner riêng biệt đang phục vụ text model của bạn. **Expected:** `RegisterBackend` chỉ xuất hiện như
> một definition (không có lời gọi nào), `model.New(` không có caller non-test nào, vậy mà `model/models/` lại đầy
> architecture thật — và trong lúc đó một subprocess `llama-server` mới là cái thực sự trả lời prompt của bạn. Bạn đã
> chứng minh trạng thái migration từ cả hai đầu: framework có mặt, đề máy tắt, subprocess làm việc.

---

## 5.8 Checkpoint

1. Chính xác: ở `v0.30.8` có một cgo bridge từ Go vào llama.cpp không? Nếu không, thì *cái gì* mới là integration của
   llama.cpp, và cái cgo trong cây source thực sự đi về đâu?
2. Kể tên ba interface định nghĩa native Go engine và một method tiêu biểu của mỗi cái.
3. Đọc thân của `NewBackend` từ trí nhớ. Vì sao nó trả về "unsupported backend," và thiếu đúng một thứ gì để bật sáng
   Go engine?
4. Giải thích struct tag `gguf:"token_embd"`. `populateFields` làm gì với nó, và nó mô phỏng theo pattern quen thuộc nào
   của standard library?
5. Cùng một model, hai engine: chỗ nào bạn đọc được forward pass dưới dạng Go từng dòng, và chỗ nào nó là một subprocess
   mờ đục?
6. Vì sao Ollama duy trì hai engine cùng lúc thay vì chỉ chọn lấy một?

> Nếu câu #1 còn mờ, đọc lại §5.2 — cái myth về cgo làm gần như ai cũng vấp. Nếu câu #3 còn mờ, đọc lại §5.3; cái
> `RegisterBackend` còn thiếu là toàn bộ lý do Go engine nằm im, và nó là thứ cần re-check trên mỗi tag mới.

---

## 🔌 Connect to your past (QCS605 / Hexagon DSP)

Bạn đã sống qua đúng cuộc migration này, chỉ từ chiều ngược lại. Trên QCS605 cái "incumbent engine" là thư viện đã tối ưu
của vendor — nhanh, rộng, nhưng là một black box bạn với tới qua một đường biên và khó mà mở rộng. Mỗi lần cần một op mà
thư viện không hỗ trợ, bạn đối mặt đúng lựa chọn Ollama đang đối mặt: cứ tiếp tục patch quanh cái engine ngoại lai, hay
tự build cái của mình. Ollama đang build cái của mình — và interface `ml.Tensor` (`Mulmat`, `RMSNorm`, fused attention) chính
xác là cái op-set mà bạn sẽ phải implement và tune bằng tay cho các vector unit của Hexagon. Cái weight binding dựa trên
reflection hẳn đã tiết kiệm cho bạn nhiều ngày trời của thứ wiring giòn giòn kiểu "load tensor 47 vào scratch region 3"
mà bạn từng viết tay. Và chiến lược dual-engine — ship phía sau đường đã được chứng minh, chuyển theo từng architecture
khi sẵn sàng, không bao giờ làm hỏng của người dùng — là cách duy nhất tỉnh táo để thay một accelerator runtime chịu
lực, đúng cái migration mà bạn hẳn đã đánh đổi tất cả để có thay vì một cú rewrite big-bang đầy rủi ro. Bài học này mang
đi được và bạn vốn đã biết một nửa: cứ sở hữu cái hot loop *rốt cuộc*, nhưng giành lấy cú chuyển từng architecture một.
Tiếp theo ta đi vào bên trong cái memory làm hot loop đó chạy nhanh trên cả hai engine — cái KV cache.

**Next:** [Chapter 6 — KV Cache & Memory Management →](06-kv-cache-and-memory.md)
