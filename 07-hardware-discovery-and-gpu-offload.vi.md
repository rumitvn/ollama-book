# Chapter 7 — Hardware Discovery & GPU/Accelerator Offload

> **Goal:** Chạm tới phần cứng thật. Hiểu Ollama phát hiện các accelerator của bạn ra sao — CUDA, ROCm, Metal, Vulkan —
> đọc VRAM trống của chúng thế nào, xử lý riêng **Jetson/Tegra và các integrated GPU** ra sao, rồi biến tất cả những
> thứ đó thành cái quyết định placement mà scheduler đã đưa ra ở Chương 3. Đây chính là chương được dựng cho cái quá khứ
> QCS605/Hexagon của bạn. Grounded in `ollama/ollama` at **`v0.30.8`** (`12e0437`).

---

## 7.1 Vì sao quan trọng

Mọi quyết định về memory trong cuốn sách này đều dựa trên một sự thật mà daemon phải tự đi *phát hiện*: còn bao nhiêu
VRAM trống, trên mấy device, loại gì. Việc phát hiện đó khó thật sự — có tới bốn GPU API, driver thì nói dối,
integrated GPU thì xài chung system RAM, còn mấy board nhúng như Jetson lại có luật riêng. Đây là chỗ Ollama tìm ra
nó thực sự đang chạy trên phần cứng nào, và là đường thẳng nhất nối tới cái nền edge của bạn: quyết định cái gì chạy
trên accelerator vs trên host, dưới một budget memory cố định, trên silicon heterogeneous — đó *đúng nghĩa đen* là
công việc bạn từng làm trên con QCS605.

---

## 7.2 Việc phát hiện tự nó cũng là một subprocess probe

Đây là cái mấu kiến trúc nối ngược về Chương 4: Ollama không enumerate GPU bằng in-process cgo. Nó **spawn một runner
rồi hỏi runner đó.** `GPUDevices` (`discover/runner.go:36`) bootstrap bằng cách glob các runner library theo từng
accelerator, launch một `llama-server` cho mỗi library, rồi gọi endpoint `/info` của nó để lấy về một list các
`DeviceInfo`. Vẫn đúng cái kỷ luật subprocess-boundary từ Chương 4, giờ tái dùng cho hardware discovery — cái runner
biết cách nói chuyện với CUDA chính là thẩm quyền về việc có những CUDA device nào tồn tại.

Bản ghi device là `DeviceInfo` (`ml/device.go:277`). Những field lèo lái mọi quyết định:

| Field | Line | Meaning |
|---|---|---|
| `Integrated bool` | `:292` | xài chung system RAM (iGPU) vs VRAM rời |
| `TotalMemory uint64` | `:299` | tổng memory của device |
| `FreeMemory uint64` | `:302` | thực sự còn trống ngay lúc này |
| `GFXTarget` | `:322` | chuỗi gfx của AMD (vd `gfx1151`) |
| `Library` (via `DeviceID`) | — | backend nào: CUDA / ROCm / Metal / Vulkan |

> 🧠 **Mental model:** discovery là "spawn thằng chuyên gia, hỏi nó, cache lại câu trả lời." Runner library của mỗi
> accelerator là thứ duy nhất thật sự biết free memory của accelerator đó, nên Ollama hỏi *chính nó* qua đúng cái HTTP
> boundary vẫn dùng cho inference. Free memory sau đó được refresh từ các runner đang sống khi model load và unload.

---

## 7.3 Bốn library, và chuyện driver nói dối

Mỗi GPU API cần một cách xử lý riêng, và phần lớn `discover/` là mô sẹo tích lại từ chuyện "driver báo một thứ mà ta
không tin được":

- **CUDA** — `filterOldCUDADriver` (`discover/cuda_compat.go:10`) loại bỏ những device có compute capability cũ quá so
  với driver đang cài (compute < 7 cần driver ≥ 570).
- **ROCm** — `discover/amd.go` parse gfx target từ stderr, tôn trọng `HSA_OVERRIDE_GFX_VERSION`, gate theo việc
  rocBLAS có thật sự ship kernel cho cái gfx đó không, và trên Linux thì đọc KFD/sysfs để phân biệt integrated với rời.
- **Metal** — `discover/gpu_darwin.go` cộng một file cgo `.m` đọc `recommendedMaxWorkingSetSize` và Mach
  `vm_statistics64` để lấy free memory. Trên Apple Silicon, "VRAM" *chính là* system RAM (unified memory).
- **Vulkan** — `discover/vulkan.go` phát hiện các device unified-memory (UMA) từ dòng log
  `ggml_vulkan: … uma: 0/1` của runner.

Cái floor dự trữ từ Chương 3 cũng sống ở đây: `MinimumMemory()` (`ml/device.go:359`) trả về 512 MiB trên Metal,
457 MiB ở chỗ khác — phần memory Ollama từ chối tính là available, vì runtime sẽ cần đúng nó cho các buffer ngay khi
vừa load.

---

## 7.4 Đường đi embedded: Jetson, Tegra, và các integrated GPU

Đây là mục gần nhà bạn nhất. Ollama xử lý first-class đúng cái loại silicon unified-memory, integrated, nhúng mà bạn
từng làm.

**Jetson / Tegra.** `CudaTegra` (`discover/gpu.go:18`) đọc biến môi trường `JETSON_JETPACK`, còn
`cudaJetpack()` (`discover/gpu.go:40`) ánh xạ bản L4T sang một JetPack runner variant — L4T 35 → jetpack5,
L4T 36 → jetpack6 — bằng cách đọc `/etc/nv_tegra_release` để phát hiện. Rồi bootstrap chọn đúng runner library
`cuda_jetpack*` khớp và bỏ qua mấy cái còn lại. Comment trong source còn nêu thẳng động cơ:
*reducing Ollama-allocated overhead on L4T/Jetson devices.* Trên một board nhúng, từng megabyte dự trữ đều đáng giá —
điều bạn chẳng cần ai giải thích.

**Integrated GPU.** `filterIntegratedGPUs` (`discover/runner.go:373`) mặc định loại các iGPU trừ khi chúng nằm trong
một allow-list (Apple Silicon luôn được giữ; vài ROCm target cụ thể như `gfx1151` — con Radeon 8060S trong Ryzen AI
Max+ — được cho qua) hoặc `OLLAMA_IGPU_ENABLE` được set. Cái heuristic phát hiện integrated của ROCm
(`discover/amd.go:370`) là một mẩu edge-pragmatism đẹp: một device có **≤ 4 GiB VRAM nhưng ≥ 8 GiB shared GTT, và
GTT ≥ 4× VRAM**, thì bị coi là integrated.

**Unified-memory accounting.** Với integrated GPU, "GPU free memory" là một baseline gây hiểu lầm vì GPU và CPU xài
chung một pool. Nên `availableMemoryForLoad` (`server/sched.go:929`) lấy *minimum* của system free RAM và
shared-GPU free, rồi cộng nó vào phần VRAM rời thật — để một iGPU được budget theo shared availability thực tế, chứ
không phải một con số dedicated tưởng tượng. Và placement *ưu tiên rời hơn integrated* khi hòa
(`betterPlacementGPU`), vì VRAM của card rời mới thật sự là của riêng nó.

> ⚠️ Nếu bạn chạy Ollama trên một Jetson hoặc một laptop unified-memory mà inference lại rơi về CPU, đây là chỗ code
> cần đọc. Nhiều khả năng cái iGPU đã bị `filterIntegratedGPUs` lọc ra, hoặc shared memory của nó bị
> `availableMemoryForLoad` budget một cách dè dặt. Cả hai đều là cố ý, và cả hai đều có override.

---

## 7.5 Quyết định offload, từ đầu tới cuối

Giờ ráp Chương 3 và 7 vào một bức tranh. Quyết định offload ở `v0.30.8` được **chia đôi** giữa Go (device nào, có
fit không) và runner (bao nhiêu layer, thực nhận):

**Phía Go — placement và fit (pre-spawn):**

1. `selectLlamaServerPlacement` (`server/sched.go:973`) chọn (các) device.
2. `bestSingleGPUFit` (`server/sched.go:1061`) áp luật 80%: một GPU chỉ được chọn nếu
   `predictedVRAM ≤ available × 80/100` (`server/sched.go:1065`).
3. Available mỗi device = `FreeMemory − GpuOverhead() − MinimumMemory()` (`server/sched.go:616`).
4. **Partial offload** được phát hiện bởi `explicitPartialGPUOffload` (`server/sched.go:786`): chỉ true khi bạn
   set `NumGPU` ít layer hơn số layer model có. Khi được set, cái gate full-fit bị bỏ qua để một cú tràn xuống CPU
   có chủ đích được tiến hành.

**Phía runner — layer thực nhận (post-spawn):**

5. Daemon truyền cho các GPU đã chọn cùng một argv tối giản, để `llama-server` **tự auto-detect** `-ngl`.
6. Ollama rồi parse cái split *thực tế* ngược ra từ log của runner:
   `offloadedLayersRegex` (`llm/llama_server.go:2535`) match `offloaded N/M layers to GPU`. Nếu model không thể
   offload trọn vẹn, điều đó nổi lên thành `ErrLoadRequiredFull` (Chương 3/4).

```text
discover (runner.go:36)  ── spawn llama-server per lib ─► GET /info ─► []DeviceInfo
   filterIntegratedGPUs / Jetson cudaJetpack / filter old drivers
        │  FreeMemory, Integrated, GFXTarget …
        ▼
scheduler.load (sched.go:492)
   predicted = weights + KVcache          (Ch 6 formula)
   selectLlamaServerPlacement ─► bestSingleGPUFit:  predicted ≤ avail × 0.80 ?  (prefers discrete)
   avail = FreeMemory − GpuOverhead − MinimumMemory(512/457 MiB)
        │  (skip full-fit gate if explicitPartialGPUOffload)
        ▼
   llama.Load ─► spawn with -ngl auto ─► llama-server picks layer count from free VRAM
        ▼
   parse "offloaded N/M layers to GPU"  ─► realized split   (llama_server.go:2535)
```

> 🧠 **Mental model:** Ollama sở hữu *device nào và nó có fit không*; runner sở hữu *bao nhiêu layer đáp xuống đó*.
> Cách chia này mới hơn phần lớn tutorial — Ollama đời cũ tính layer trong Go (`EstimateGPULayers`, giờ đã biến mất).
> Với mỗi tag mới, luôn kiểm tra xem bên nào đang sở hữu con số layer.

---

## 7.6 Lab 7 — đọc phần cứng của bạn qua con mắt của Ollama

Xem chính xác Ollama đã phát hiện được gì và đã đặt model của bạn ra sao.

```bash
# 1. what did discovery find? (debug log at daemon start)
OLLAMA_DEBUG=1 ollama serve     # grep the startup for: "inference compute", library, total/free memory

# 2. the realized offload split for a load
ollama run llama3.2 "hi" >/dev/null
ollama ps        # the "PROCESSOR" column: 100% GPU, or a GPU/CPU split?

# 3. force a partial offload and watch the split change
curl -s http://localhost:11434/api/generate \
  -d '{"model":"llama3.2","prompt":"hi","options":{"num_gpu":8},"keep_alive":"2m"}' >/dev/null
ollama ps        # now a GPU/CPU split — you asked for only 8 layers on GPU
```

> 🧪 **Record in `labs/lab7-hardware.md`:** từ debug log, lấy library của device (CUDA/ROCm/Metal/Vulkan),
> total và free memory, và nó có bị đánh cờ integrated không; từ `ollama ps`, lấy cái split PROCESSOR ở mức mặc định
> vs `num_gpu:8`. **Expected:** startup log liệt kê accelerator của bạn cùng VRAM trống của nó (và trên một
> Jetson/iGPU, cái xử lý integrated từ §7.4 sẽ kích hoạt); ở mặc định model nằm trọn trên GPU (hoặc tràn nếu không
> lọt luật 80%), còn `num_gpu:8` ép ra một partial offload tường minh — một cú GPU/CPU split do chính bạn chọn,
> qua `explicitPartialGPUOffload`. Vậy là bạn vừa tận mắt xem §7.5 quyết định placement trên chính silicon của mình.

---

## 7.7 Checkpoint

1. Ollama enumerate GPU bằng cách nào — in-process, hay bằng một cơ chế nào khác? Nó hỏi cái gì, và hỏi ai?
2. Kể tên bốn GPU library và một vấn đề trust mà mỗi cái phải xử lý.
3. `MinimumMemory` là gì, và vì sao scheduler trừ nó ra trước khi áp luật 80%?
4. Đi lại đường Jetson: env var nào và function nào chọn ra runner variant, và vì sao điều đó quan trọng trên một
   board nhúng?
5. Available memory của một integrated GPU được tính khác với một card rời như thế nào, và vì sao?
6. Ở `v0.30.8`, ai quyết định con số *layer* trên GPU — Go hay runner — và daemon học được cái split thực tế bằng
   cách nào?

> Nếu câu #5 còn mờ, đọc lại §7.4 — unified-memory accounting là cái mấu chốt của edge deployment và là thứ hay bị
> đọc nhầm nhất. Nếu câu #6 còn mờ, đọc lại §7.5; cái chia Go/runner là câu chuyện offload hiện đại.

---

## 🔌 Connect to your past (QCS605 / Hexagon DSP)

Chương này chính là công việc hằng ngày của bạn, hết chuyện. Trên con QCS605 bạn có heterogeneous compute — CPU, GPU,
DSP — với *unified memory* xài chung khắp cả, và những quyết định khó nhất của bạn đúng là mấy cái ở §7.4–§7.5: đây có
phải một integrated device nơi "GPU memory" thật ra là system memory mà tôi cũng đang dùng cho mọi thứ khác không? Tôi
phải chừa lại bao nhiêu headroom trước khi mấy cú allocation của chính runtime OOM mình? Tôi thật sự đẩy được bao nhiêu
layer lên accelerator trước khi tràn? Cái `availableMemoryForLoad` của Ollama lấy `min(systemFree, sharedGPUFree)` đúng
là kiểu unified-memory accounting bạn từng làm bằng tay để DSP và host không giành nhau cùng một pool. Cái floor
`MinimumMemory` của nó là phần scratch dự trữ của bạn. Cái xử lý Jetson của nó — đọc `/etc/nv_tegra_release` để cắt
overhead trên L4T — là kiểu tinh chỉnh embedded-target mà bạn từng viết board-support package cho. Và cái offload split
là bài toán layer-assignment cũ của bạn, giờ được đàm phán giữa một control plane bằng Go và một runner tự auto-detect.
Bạn sẽ đọc thư mục này nhanh hơn bất kỳ ai, vì bạn đã debug từng failure mode trong đó trên silicon thật. Chương cuối
lùi ra tới rìa ngoài cùng của hệ thống — cái API surface — và chỉ cho bạn cách giữ cho toàn bộ tấm bản đồ này luôn cập
nhật khi Ollama phóng về phía trước.

**Next:** [Chapter 8 — Capstone: The API Surface & Staying Current →](08-capstone-api-and-staying-current.md)
