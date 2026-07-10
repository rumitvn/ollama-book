# Chapter 3 — The Scheduler & the Runner Lifecycle ★

> **Goal:** Hiểu cho được abstraction trung tâm của Ollama: **quyết định cái gì vừa ở đâu, rồi giữ nó sống
> đúng bằng khoảng thời gian còn được cần đến.** Ta mổ xẻ `server/sched.go` — cái file mà cả daemon xoay
> quanh — qua bốn case study: (A) nó ước lượng VRAM và chọn GPU bằng *quy tắc vừa-80%* như thế nào, (B) nó
> khởi chạy một runner và theo dõi lifecycle của runner đó ra sao, (C) nó phục vụ song song các request
> parallel lẫn multi-model đồng thời bằng cách nào, và (D) nó hồi phục sau một lần load bị out-of-memory và
> evict các runner rảnh rỗi theo timer `keep_alive` như thế nào. Neo vào `ollama/ollama` tại **`v0.30.8`**
> (`12e0437`).
>
> Đây là chương flagship. Cứ thong thả; đọc hết mọi file được trích.

---

## 3.1 Vì sao quan trọng

Mọi thứ còn lại trong Ollama chỉ là đường ống chạy quanh đúng cái file này. CLI là một client; các handler là
adapter; runner là một subprocess. **Scheduler** mới là phần làm cái việc suy nghĩ khó nhằn thật sự — đúng cái
kiểu suy nghĩ mà bạn từng phải làm bằng tay trên Hexagon: *cho một memory budget cố định và một model đã biết
hình dạng, nó có vừa không? Vừa trên device nào? Nếu không vừa thì evict cái gì? Và một khi đã load rồi, khi
nào thì tháo nó xuống để đòi lại memory?*

Vòng lặp nóng của một bundler chỉ chạy một lần lúc build. Scheduler của Ollama chạy **mỗi request, trực tiếp,
với giới hạn phần cứng thật**, và nó phải đúng dưới concurrency — hai model, các request parallel, một lần
load vọt quá VRAM ngay giữa chừng. `sched.go` dài 1739 dòng vì những case đó khó thật. Chương này dài vì nó
xứng đáng: hiểu `sched.go` là hiểu Ollama.

---

## 3.2 Mô hình dữ liệu

Hai struct gánh toàn bộ state. Trước hết là bản thân `Scheduler` (`server/sched.go:61`) — nó gần như toàn là
**channel** (mấy cái băng chuyền từ §0.4) cộng một map được canh gác:

| Field | Line | Purpose |
|---|---|---|
| `pendingReqCh chan *LlmRequest` | `:62` | hàng đợi vào của các request cần một runner |
| `finishedReqCh chan *LlmRequest` | `:63` | context của một request đã xong → giảm refcount |
| `expiredCh chan *runnerRef` | `:64` | một runner nên bị tháo xuống (idle / bị evict) |
| `unloadedCh chan any` | `:65` | một runner đã unload xong + VRAM đã hồi phục |
| `loadedMu sync.Mutex` | `:68` | canh gác `loaded` và `activeLoading` |
| `loaded map[string]*runnerRef` | `:75` | mọi runner đang thường trú, key theo model |
| `loadFn` / `newServerFn` / `getGpuFn` | `:77`–`:79` | các lớp gián tiếp (override được trong test) tới `load`, `llm.NewLlamaServer`, GPU discovery |

Thứ hai là `runnerRef` (`server/sched.go:1339`) — một model runner thường trú cùng sổ sách của nó:

| Field | Line | Purpose |
|---|---|---|
| `refCount uint` | `:1341` | số request đang bay; không unload được khi còn > 0 |
| `llama llm.LlamaServer` | `:1343` | handle tới process runner thật |
| `gpus []ml.DeviceID` | `:1346` | nó được đặt lên những device nào |
| `vramSize` / `totalSize` | `:1349`–`:1350` | dấu chân memory (dùng trong phép tính hồi phục) |
| `sessionDuration time.Duration` | `:1352` | cửa sổ `keep_alive` |
| `expireTimer *time.Timer` | `:1353` | bắn sau `sessionDuration` → đẩy vào `expiredCh` |
| `numParallel int` | `:1359` | mức parallel nó được khởi chạy cùng |
| `*api.Options` (embedded) | `:1365` | các launch option |

Cái request chảy xuyên qua là `LlmRequest` (`server/sched.go:30`): một context, các channel `successCh`/`errCh`,
và một tập cờ "auto" (`numCtxAuto`, `numBatchAuto`, `oomRetryAttempted`) điều khiển phần OOM recovery trong
case study D.

> 🧠 **Mental model:** scheduler là **một map các runner thường trú được canh bởi một mutex, cộng bốn channel
> lái một state machine chạy trên nó.** Request vào bằng một channel, các sự kiện finish và expiry vào bằng hai
> channel nữa, và channel thứ tư (`unloadedCh`) là cái bắt tay "VRAM lại trống rồi, cứ tiến hành đi." Toàn bộ
> phần dưới đây là câu vừa rồi được kể chi tiết.

Cả bộ máy được lái bởi hai goroutine sinh ra trong `Run` (`server/sched.go:210`): `processPending`
(`:221`) và `processCompleted` (`:363`).

```text
        GetRunner / getRunner (sched.go:131,165)
                     │  already loaded & reusable?
            ┌────────┴────────┐
          yes                 no
            │                  │
   useLoadedRunner       pendingReqCh ───────────────┐
   (refCount++, :471)     (cap = MaxQueue)           ▼
            │                          ┌───────────────────────────────┐
            │                          │ processPending  (goroutine 1)  │
            │                          │   sched.go:221                 │
            │                          │  snapshot loaded/GPUs          │
            │                          │  loadFn → load (:492)          │
            │                          │  needs evict? expiredCh ──┐    │
            │                          │  wait <-unloadedCh ◄──────┼─┐  │
            ▼                          └───────────────────────────┼─┼──┘
     successCh / errCh ◄── delivered by the load goroutine         │ │
                                                                   │ │
   req.ctx.Done() ─go─► finishedReqCh ──┐                          │ │
                                        ▼                          │ │
                       ┌───────────────────────────────────────┐  │ │
                       │ processCompleted (goroutine 2) :363    │  │ │
                       │  finishedReqCh: refCount--; arm timer  │  │ │
   expireTimer ───────►│  expiredCh: waitForVRAMRecovery        │  │ │
   (sessionDuration)   │    → unload → delete(loaded)           │  │ │
                       │    → unloadedCh ───────────────────────┼──┘ │
                       └────────────────────────────────────────┘    │
                          evictAllAndWait (:1598) drains ─────────────┘
```

---

## 3.3 Case study A — VRAM fitting and the 80% rule

Câu hỏi: *model này có vừa không, và vừa trên GPU nào?* Nó được trả lời trong `load`
(`server/sched.go:492`) trước khi bất kỳ runner nào được khởi động. Các bước, theo thứ tự:

**1. Parallelism.** `load` đọc `OLLAMA_NUM_PARALLEL` (`server/sched.go:493`), ép nó về 1 cho embedding và một
vài architecture không an toàn. Parallelism nhân lên context, mà context lại nhân lên KV cache, nên nó là một
đầu vào của phép ước lượng memory.

**2. Đọc hình dạng, dự đoán context.** `llm.LoadModel` trả về `*ggml.GGML` `f` (đống metadata ở Chapter 2). Từ
đó, `effectiveLlamaServerContext` (`server/sched.go:794`) tính context thật là
`effectiveModelContext(numCtx, f) * numParallel` — và `effectiveModelContext` (`:145`) kẹp cái `num_ctx` bạn
xin xuống bằng context *đã được train* của model (`modelTrainContext`, `:149`, hàm này đọc
`f.KV().ContextLength()`). Bạn không thể đòi nhiều context hơn mức model được train.

**3. Dự đoán VRAM.** `predicted := llm.PredictServerVRAM(modelPath, f, predictedCtx)`
(`server/sched.go:532`, định nghĩa ở `llm/llama_server.go:2474`). Đây là weights (≈ kích thước file) + công
thức KV-cache (Chapter 6): `2 × layers × kvHeads × headDim × numCtx × sizeof(dtype)`.

**4. Chọn (các) GPU.** `selectLlamaServerPlacement` (`server/sched.go:973`) chọn chỗ đặt. Với ≤1 GPU hoặc
`NumGPU==0` nó trả về hết. Ngược lại, trừ khi `OLLAMA_SCHED_SPREAD` được bật, nó thử
`bestSingleGPUFit` (`server/sched.go:1061`) — và đây chính là **quy tắc 80%** (`server/sched.go:1065`): một
model chỉ được đặt lên một GPU đơn nếu `predictedVRAM ≤ available × 80/100`. Khoảng headroom 20% hấp thụ phần
fragmentation, compute buffer, và sai số đo đạc. Nếu không GPU đơn nào qua được vạch, nó lùi về trải đều trên
một nhóm GPU (`bestGPUGroupByAvailableMemory`, `:1087`).

**5. Tính cả overhead.** Memory "available" của mỗi GPU không phải là VRAM trống thô — nó là
`FreeMemory − GpuOverhead() − MinimumMemory()` (`server/sched.go:616`), trong đó `MinimumMemory` là 512 MiB
trên Metal, 457 MiB ở chỗ khác (`ml/device.go:359`). Scheduler luôn giữ lại một mức sàn.

**6. Cổng vừa-hay-không (khi đã có model khác được load).** Nếu bạn đang load *bên cạnh* một model thường trú
(`requireFull && len(s.loaded) > 0` và bạn không xin một partial offload), scheduler lại so `predicted` với
**80% của free memory** một lần nữa (`server/sched.go:543`–`:557`). Vượt vạch → trả về `true`, nghĩa là "evict
cái gì đó để dọn chỗ" (case study D). Dưới vạch → "vừa được cùng lúc," tiến hành.

> 🧠 **Mental model:** scheduler không bao giờ tin 100% VRAM. Nó lập budget dựa trên **80% của available, trừ
> đi một mức sàn cố định**, tính từ GGUF metadata — không bao giờ từ một lần thử load. Đây đúng là khoảng
> headroom thận trọng bạn từng chừa lại trên DSP để một model "vừa khít" trên giấy không OOM ngay khoảnh khắc
> runtime cấp phát mấy cái scratch buffer của nó.

> ⚠️ Một chỗ tinh tế cực kỳ quan trọng ở v0.30.8: scheduler quyết định *chỗ đặt và độ vừa*, nhưng nó **không**
> tự chọn số layer đem offload. Nó giao các GPU đã chọn cho runner kèm một cờ `requireFull`, và
> `llama-server` tự động dò số layer (`-ngl auto`). Rồi Ollama đọc ngược cái split đã thực hiện ra từ log của
> runner. Ollama đời cũ có một `EstimateGPULayers` ở phía Go; giờ nó không còn nữa. (Nói thêm ở Chapter 7.)

---

## 3.4 Case study B — launching a runner and its lifecycle

Một khi `load` quyết là model vừa, nó dựng và khởi động một runner. `GetRunner` (`server/sched.go:131`) là
cửa vào công khai; nó gọi `getRunner` (`:165`), hàm này kẹp `NumCtx`, dựng `LlmRequest` với các channel kết quả
có buffer, rồi hoặc tái dùng một runner đã load hoặc đẩy vào `pendingReqCh`.

Bên trong `load`, dưới `loadedMu`:

1. **Dựng server.** `s.newServerFn(...)` (`server/sched.go:573`) → `llm.NewLlamaServer`
   (`llm/server.go:108`) tạo object runner (chưa khởi động process đâu) và giữ tạm nó thành
   `s.activeLoading` (`:597`) — mỗi lúc chỉ một model được load.
2. **Khởi động nó.** Sau khi nhả lock, `gpuIDs, err := llama.Load(...)` (`server/sched.go:627`) mới thật sự
   sinh ra subprocess `llama-server` và đợi nó.
3. **Bọc nó vào một `runnerRef`.** `server/sched.go:696`–`:716`: chộp lấy handle `llama`, các `gpus`,
   `sessionDuration`, `totalSize`/`vramSize` từ `llama.MemorySize()`, và `pid` từ `llama.Pid()`.
4. **Đăng ký nó.** Chèn vào map `loaded` dưới `loadedMu` (`:728`), xoá `activeLoading`.
5. **Đợi tới lúc chạy, bất đồng bộ.** Một goroutine (`server/sched.go:732`–`:753`) gọi
   `llama.WaitUntilRunning`; nếu thành công nó set `refCount++`, `loading=false`, nối một watcher canh
   context-done sẽ đẩy request lên `finishedReqCh`, và cuối cùng **giao runner qua `successCh`** — đây chính là
   thứ mở khoá cho `scheduleRunner` quay lại trong handler (Chapter 1, bước 8). Nếu thất bại nó đẩy
   `expiredCh` để tháo cái runner mới load được nửa chừng.

Đường **reuse** rẻ hơn nhiều. `useLoadedRunner` (`server/sched.go:471`): lock, `refCount++`, dừng mọi timer
expire đang chờ, làm mới session duration, giao runner, và khởi động watcher context-done. Không sinh process,
không ước lượng VRAM — đây là đường "`ollama run` lần thứ hai là tức thì" ở Chapter 1.

```text
 [PENDING] ── load() ──► [LOADING] ── WaitUntilRunning ok ──► [LOADED] ──► serving (refCount++/--)
   on pendingReqCh        refMu held, in `loaded`               │  reuse: useLoadedRunner refCount++
                              │ WaitUntilRunning err             │  refCount==0 → arm/fire expireTimer
                              ▼                                  ▼
                          (push expiredCh) ───────────────► [EXPIRED] ── waitForVRAMRecovery ──► unload()
                                                                  │           → delete(loaded)
                                                                  ▼           → unloadedCh signal
                                                              [UNLOADED]
```

---

## 3.5 Case study C — concurrency: parallel and multi-model

Scheduler phục vụ cùng lúc ba kiểu concurrency, và kỷ luật là "một mutex cho cái map, một mutex cho mỗi runner."

**Các request parallel tới cùng một model.** Khi một request tới mà đã có một runner phù hợp được load,
`useLoadedRunner` (`server/sched.go:471`) chỉ việc tăng `refCount` (`:474`) rồi trả lại *đúng cái* runner đó.
Runner được khởi chạy với `numParallel` slot; nhiều request đang bay dùng chung nó. Không load mới.

**Nhiều model cùng lúc.** `processPending` (`server/sched.go:221`) đọc `MaxRunners` từ
`OLLAMA_MAX_LOADED_MODELS`, mặc định là một mức trần tự động `defaultModelsPerGPU × max(gpuCount, 1)` —
trong đó `defaultModelsPerGPU = 3` (`server/sched.go:87`). Mỗi model là một key riêng trong map `loaded`.
Vòng lặp scheduling (`:239`) chụp snapshot cái map dưới `loadedMu` rồi rẽ ba nhánh:

- có runner phù hợp → reuse/reload nó;
- đang chạm trần runner → `findRunnerToUnload` (`:261`) chọn một nạn nhân;
- còn chỗ → tính tình hình GPU rồi `loadFn(...)` một runner mới.

**Model đầu tiên vs model thêm vào.** Model đầu tiên load với `requireFull=false` (`server/sched.go:296`) — nó
được phép tràn xuống system RAM nếu buộc phải. Mỗi model *thêm vào* load với `requireFull=true`
(`:306`): nếu nó không vừa trọn vẹn bên cạnh đám thường trú, `load` trả về `true` và vòng lặp evict.

**Kỷ luật khoá.** `loadedMu` canh mọi lần đọc/ghi `loaded` và `activeLoading`; `refMu` của mỗi runner canh
`refCount` và các timer của chính nó. Chính lối khoá hai tầng đó là lý do một request đang kết thúc (đụng vào
`refMu` của một runner) không bao giờ chặn scheduler đặt một model khác (đụng vào `loadedMu`).

> 🧠 **Mental model:** **parallel bên trong một model là một refcount; concurrency giữa các model là một map có
> trần.** Một request hoặc tăng một counter trên runner đã có, hoặc chiếm một slot trong map (có thể phải
> evict). Hai cái khoá giữ cho hai trục đó độc lập với nhau.

---

## 3.6 Case study D — OOM recovery and keep-alive eviction

Đây là phần tinh vi nhất, và cũng "biên" nhất. Hai áp lực: một lần load quá to, và một runner rảnh quá lâu.

**Keep-alive eviction.** Khi một request kết thúc, `processCompleted` giảm `refCount`
(`server/sched.go:380`). Nếu nó về 0, nó tra `sessionDuration` (từ `keep_alive` của bạn, hoặc
`OLLAMA_KEEP_ALIVE`): nếu ≤ 0, expire ngay lập tức; ngược lại nạp `time.AfterFunc(sessionDuration, …)`
(`:391`), cái này sẽ đẩy runner lên `expiredCh` khi nó bắn. Khi expire, runner được unload và xoá khỏi map
(`:410`–`:463`). Chính cái timer đó là lý do `ollama ps` hiện một `until` vài phút nữa, và là lý do một model
rảnh lặng lẽ biến mất — đúng thứ bạn đã quan sát ở Lab 1.

**Đợi VRAM hồi phục.** Unload không tức thì — giải phóng GPU memory là bất đồng bộ. Nên sau `unload`,
`waitForVRAMRecovery` (`server/sched.go:1449`) **poll** device mỗi 250 ms cho tới khi ~75% của `vramSize` của
runner thật sự được đòi lại (hoặc timeout 5 s). Chỉ khi đó nó mới báo `unloadedCh`, để cái `processPending`
đang bị chặn tiến hành load model mới vào chỗ đã thực sự trống. (Nó bỏ qua bước đợi này với CPU/Metal/tích hợp,
nơi mô hình kế toán memory khác đi.)

**OOM lúc load → co context lại.** Nếu một lần load thất bại vì out-of-memory và context được suy ra tự động,
`reduceAutoNumCtxForLoadOOM` (`server/sched.go:758`) hạ `num_ctx` xuống một nấc (32768 → 4096 → bỏ cuộc qua
`nextLowerAutoNumCtx`), tính lại batch, và trả về `ok=true` để `load` thử lại với dấu chân nhỏ hơn. Cờ
`oomRetryAttempted` chặn một vòng lặp vô tận.

**OOM khi đang có model khác load → evict tất cả phần còn lại.** Nếu OOM xảy ra trong lúc *các* model khác đang
thường trú, scheduler thay vào đó gọi `evictAllAndWait` (`server/sched.go:1598`), hàm này expire mọi runner
trừ cái đang được load và rút cạn một `unloadedCh` cho mỗi runner bị evict — dọn sạch bàn để model mới được thử
trong điều kiện thoáng.

**Runtime OOM (trong lúc inference).** Nếu một model *đang chạy* OOM giữa lúc generate,
`expireRunnersForRuntimeOOM` (`server/sched.go:1640`) expire tất cả runner đã load để giải phóng memory trước
khi request kế tiếp thử lại.

> 🧠 **Mental model:** scheduler coi OOM là một **cuộc thương lượng, không phải một cú crash.** Trước hết thử
> một context nhỏ hơn; nếu đó không phải vấn đề, evict mấy tenant kia; nếu là một model đang sống, giải phóng
> tất cả rồi thử lại. Và nó không bao giờ giả định VRAM vừa giải phóng là có sẵn ngay — nó *đợi và kiểm chứng*
> trước khi tái dùng. Cái vòng "giải phóng, rồi poll cho tới khi thực sự trống" đó là đoạn code có mùi "biên"
> nhất trong cả Ollama.

---

## 3.7 Lab 3 — watch fit, eviction, and keep-alive

Với daemon đang chạy, lái scheduler đi qua các quyết định của nó rồi đọc chúng trong log.

```bash
# 1. turn on debug logging and (re)start the daemon
OLLAMA_DEBUG=1 ollama serve     # watch this terminal

# 2. in another terminal: load a model with a SHORT keep-alive, then watch it expire
curl -s http://localhost:11434/api/generate \
  -d '{"model":"llama3.2","prompt":"hi","keep_alive":"15s"}' >/dev/null
ollama ps                        # note the "until" ~15s out
sleep 20 && ollama ps            # gone — keep-alive eviction

# 3. force a fit/eviction decision: load two models, watch the second's placement
ollama run llama3.2 "one" >/dev/null
ollama run qwen2.5 "two"  >/dev/null
ollama ps                        # how many are co-resident?
```

> 🧪 **Ghi vào `labs/lab3-scheduler.md`:** (a) giá trị `until` trong `ollama ps` so với `keep_alive` của bạn;
> (b) các dòng debug log quanh phần ước lượng VRAM và chỗ đặt GPU cho model thứ hai (grep output `serve` tìm
> `memory`, `offload`, `available`, `evict`); (c) cả hai model có ở lại loaded hay một cái bị evict.
> **Expected:** `keep_alive:"15s"` cho ra một `until` cỡ ~15 s nữa và runner biến mất sau khi timer bắn;
> load model thứ hai in ra một VRAM prediction và một quyết định chỗ đặt, rồi hoặc co-load (vừa) hoặc evict
> cái đầu (không vừa dưới quy tắc 80%). Bạn vừa tận mắt xem §3.3 và §3.6 diễn ra trên chính phần cứng của mình.

---

## 3.8 Checkpoint

1. Kể lại mô hình dữ liệu của scheduler từ trí nhớ: trong struct `Scheduler` có gì, và trong một `runnerRef`
   có gì? Hai goroutine nào lái mọi thứ?
2. Đi lại quyết định VRAM-fit trong `load`: kích thước dự đoán đến từ đâu, và quy tắc 80% *chính xác* đang so
   với cái gì?
3. Phân biệt đường load với đường reuse. Cái nào sinh ra một process, cái nào chỉ tăng một counter — và mỗi cái
   ở file:line nào?
4. Scheduler phục vụ các request parallel tới một model vs các request đồng thời tới các model khác nhau như
   thế nào? Kể tên hai cái khoá và mỗi cái bảo vệ cái gì.
5. Mô tả ba phản ứng với OOM (co auto-ctx, evict-others, runtime-OOM). Mỗi cái được dùng khi nào?
6. Vì sao `waitForVRAMRecovery` tồn tại — không có nó thì bạn dính bug gì?

> Nếu #2 còn lung lay, đọc lại §3.3 — quy tắc 80% và phép ước lượng suy từ GGUF là trái tim của chương. Nếu
> #6 còn lung lay, đọc lại §3.6; cái vòng "giải phóng, rồi poll cho tới khi trống" là điểm tinh tế mà Chapter
> 6–7 xây tiếp lên.

---

## 🔌 Connect to your past (QCS605 / Hexagon DSP)

Chương này *chính là* công việc cũ của bạn, được viết ra. Trên QCS605 bạn chính là scheduler: bạn tính dấu chân
memory của một model từ hình dạng của nó trước khi cam kết, bạn chừa headroom vì mấy cái scratch allocation của
runtime sẽ ngoạm vào phần memory "trống", bạn quyết nó đáp xuống compute island nào, và — khi một model mới cần
vào — bạn evict một cái đang thường trú rồi *đợi DMA thật sự xong* trước khi tái dùng buffer. Mỗi một nước đi đó
đều có một hàm được đặt tên ở đây: `PredictServerVRAM` là phép tính dấu chân của bạn, quy tắc 80% trong
`bestSingleGPUFit` là khoản headroom bạn chừa, `selectLlamaServerPlacement` là việc gán island, còn
`findRunnerToUnload` + `waitForVRAMRecovery` là bước evict-rồi-đợi của bạn. Cuộc thương lượng OOM ở §3.6 là
đường graceful-degradation mà bạn từng ước có thay vì một cú hard fault. Điểm khác biệt thành thật duy nhất là
số offload: bạn tự tay tinh chỉnh bao nhiêu layer đi lên accelerator; Ollama giao việc đó cho auto-detect của
`llama-server` rồi đọc kết quả ngược về. Giữ lấy sợi chỉ đó — nó là cây cầu bắc sang chương sau, nơi ta băng
qua ranh giới để vào chính cái runner mà scheduler đã khởi chạy suốt từ đầu.

**Next:** [Chapter 4 — The Runner & the Streaming Completion Loop →](04-the-runner-and-completion-loop.md)
