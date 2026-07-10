#!/usr/bin/env python3
"""Per-book configuration for the Ollama Internals Handbook.

This is the ONLY file that differs between RumitX books. engine.py next to it is
byte-identical everywhere.

Register note (see learning/CLAUDE.md): chapter titles stay in English in both
locales — they name the technology, they match each chapter's H1, and the reader
meets them in the source. Vietnamese carries the prose: descriptions, hero copy,
and UI chrome.
"""

REPO_URL = "https://github.com/rumitvn/ollama-book"   # the book's own repo (labs/ blob links)
UPSTREAM = "https://github.com/ollama/ollama"          # the project we study
UPSTREAM_NAME = "ollama/ollama"
PINNED = "v0.30.8"                                     # pinned tag (commit 12e0437)
UPSTREAM_PINNED = UPSTREAM + "/tree/" + PINNED

# code-fence languages this book uses beyond the engine's defaults
LANG_LABEL_EXTRA = {
    "rust": "Rust", "rs": "Rust", "toml": "TOML", "jsonc": "jsonc",
    "ts": "TypeScript", "typescript": "TypeScript", "tsx": "TSX",
    "sql": "SQL", "tcl": "Tcl", "make": "Makefile", "y": "Lemon",
    "go": "Go", "golang": "Go", "modelfile": "Modelfile", "dockerfile": "Dockerfile",
    "cmake": "CMake", "yaml": "YAML", "yml": "YAML", "proto": "protobuf",
}

# (number, stem, flag, {locale: (title, description)})
CHAPTERS = [
    ("00", "00-environment-and-go-refresher", "Foundation", {
        "en": ("Environment & a Go Refresher",
               "Get a green build of Ollama from source with the Go toolchain (and the cgo/CMake bridge to llama.cpp), then refresh the Go idioms the codebase leans on hardest — goroutines, channels, interfaces, and `context`."),
        "vi": ("Environment & a Go Refresher",
               "Dựng một bản build Ollama chạy xanh từ source với Go toolchain (và cây cầu cgo/CMake sang llama.cpp), rồi ôn lại những idiom Go mà codebase này dựa vào nhiều nhất — goroutine, channel, interface, và `context`."),
    }),
    ("01", "01-mental-model-and-repo-map", "Foundation", {
        "en": ("Mental Model & Repo Map",
               "Ollama's defining shape — a single daemon that turns one `ollama run` into a scheduled model runner — the layer model from CLI down to the GGML tensors, and a real end-to-end trace of one `/api/generate` request."),
        "vi": ("Mental Model & Repo Map",
               "Hình hài đặc trưng của Ollama — một daemon duy nhất biến một lệnh `ollama run` thành một model runner được scheduler điều phối — mô hình phân tầng từ CLI xuống tới các tensor GGML, và một trace thật từ đầu đến cuối của một request `/api/generate`."),
    }),
    ("02", "02-models-modelfiles-and-gguf", "Core", {
        "en": ("Models: Modelfiles, Manifests, Blobs & GGUF",
               "What a “model” actually is to Ollama: the Modelfile parser, the OCI-style manifest + content-addressed blob store, and the GGUF file the scheduler weighs — the artifacts every later chapter operates on."),
        "vi": ("Models: Modelfiles, Manifests, Blobs & GGUF",
               "Một “model” thực chất là gì đối với Ollama: bộ parser Modelfile, manifest kiểu OCI + blob store định địa chỉ theo nội dung, và file GGUF mà scheduler cân đo — những artifact mà mọi chương sau đều thao tác lên."),
    }),
    ("03", "03-the-scheduler-and-runner-lifecycle", "★ Flagship", {
        "en": ("The Scheduler & the Runner Lifecycle",
               "Ollama's central abstraction: decide what fits where, then keep it alive. Memory/GPU fitting, launching a runner, concurrency across parallel and multi-model requests, OOM auto-reduction, and keep-alive eviction — in four case studies."),
        "vi": ("The Scheduler & the Runner Lifecycle",
               "Lớp trừu tượng trung tâm của Ollama: quyết định cái gì vừa chỗ nào, rồi giữ nó sống. Fitting memory/GPU, khởi chạy một runner, concurrency giữa các request song song và đa model, tự giảm tải khi OOM, và eviction theo keep-alive — trong bốn case study."),
    }),
    ("04", "04-the-runner-and-completion-loop", "Core", {
        "en": ("The Runner & the Streaming Completion Loop",
               "What the scheduler launches: the runner subprocess. Its lifecycle and health checks, the batched decode loop, and how tokens stream back over HTTP to the handler that asked for them."),
        "vi": ("The Runner & the Streaming Completion Loop",
               "Thứ mà scheduler khởi chạy: runner subprocess. Vòng đời và health check của nó, vòng lặp decode theo batch, và cách các token stream ngược về qua HTTP tới đúng handler đã yêu cầu chúng."),
    }),
    ("05", "05-two-backends-llamacpp-and-the-go-engine", "Core", {
        "en": ("Two Backends: llama.cpp cgo & the Native Go Engine",
               "Ollama runs models two ways: the battle-tested llama.cpp runner over cgo, and a native Go ML engine. The `Backend`/`Tensor` interface, reflection-driven model loading, and how one forward pass is expressed in Go."),
        "vi": ("Two Backends: llama.cpp cgo & the Native Go Engine",
               "Ollama chạy model theo hai cách: runner llama.cpp đã dày dạn trận mạc qua cgo, và một native Go ML engine. Interface `Backend`/`Tensor`, việc load model dựa trên reflection, và cách một forward pass được biểu đạt bằng Go."),
    }),
    ("06", "06-kv-cache-and-memory", "Application", {
        "en": ("KV Cache & Memory Management",
               "Why the second token is cheap: the KV cache. The `Cache` interface, the causal attention cache, sliding-window and chunked attention, and how cache size feeds straight back into Chapter 3's memory estimates."),
        "vi": ("KV Cache & Memory Management",
               "Vì sao token thứ hai lại rẻ: KV cache. Interface `Cache`, cache cho causal attention, sliding-window và chunked attention, và cách kích thước cache dội thẳng về các ước lượng memory ở Chương 3."),
    }),
    ("07", "07-hardware-discovery-and-gpu-offload", "Application", {
        "en": ("Hardware Discovery & GPU/Accelerator Offload",
               "Where edge meets the metal: how Ollama discovers CUDA, ROCm, Metal and Vulkan devices, reads their free VRAM, and decides how many layers to offload — the decision your QCS605/Hexagon past was made for."),
        "vi": ("Hardware Discovery & GPU/Accelerator Offload",
               "Nơi edge chạm tới phần cứng: cách Ollama phát hiện các thiết bị CUDA, ROCm, Metal và Vulkan, đọc VRAM còn trống của chúng, và quyết định offload bao nhiêu layer — đúng bài toán mà quá khứ QCS605/Hexagon của bạn được sinh ra để giải."),
    }),
    ("08", "08-capstone-api-and-staying-current", "Mastery", {
        "en": ("Capstone: The API Surface & Staying Current",
               "Tie it together at the edges: the public API + OpenAI-compatibility layer and prompt templating, then read a real merged Ollama PR unaided, and re-sync the book's citations after you re-pin to a newer tag."),
        "vi": ("Capstone: The API Surface & Staying Current",
               "Buộc mọi thứ lại ở các mép: public API + lớp tương thích OpenAI và prompt templating, rồi tự đọc một PR Ollama đã merge thật mà không cần trợ giúp, và đồng bộ lại các trích dẫn của sách sau khi bạn re-pin sang một tag mới hơn."),
    }),
]

_UI_EN = {
    "chapters": "Chapters", "reference": "Reference", "glossary": "Glossary & Index",
    "glossary_short": "Glossary", "repo": "GitHub repo", "on_this_page": "On this page",
    "previous": "← Previous", "next": "Next →", "home": "Handbook", "chapter": "Chapter",
    "read_chapter": "Read chapter →", "pinned": "pinned", "single_file": "single file",
    "grounded_in": "grounded in",
    "a_publication": 'A <a href="https://rumitx.com" target="_blank" rel="noopener">RumitX</a> '
                     'publication · Edge AI, human-centric design',
}
_UI_VI = {
    "chapters": "Chương", "reference": "Tham khảo", "glossary": "Glossary & Index",
    "glossary_short": "Glossary", "repo": "GitHub repo", "on_this_page": "Trong trang này",
    "previous": "← Trước", "next": "Tiếp →", "home": "Handbook", "chapter": "Chương",
    "read_chapter": "Đọc chương →", "pinned": "pinned", "single_file": "một file",
    "grounded_in": "neo vào",
    "a_publication": 'Một ấn phẩm của <a href="https://rumitx.com" target="_blank" rel="noopener">RumitX</a> '
                     '· Edge AI, human-centric design',
}

COPY = {
    "en": {
        "brand": "Ollama Internals Handbook",
        "landing_title": "Ollama Internals Handbook · Ollama v0.30.8 from the source",
        "meta_description": "A from-the-source handbook on Ollama internals — the model scheduler and "
                            "runner lifecycle, Modelfiles, manifests and GGUF, the two inference backends "
                            "(llama.cpp over cgo and the native Go engine), the KV cache, and GPU/accelerator "
                            "offload.",
        "kicker": "● Ollama v0.30.8 · Go · from the source",
        "h1": "Understand the model server,<br>not just run it.",
        "sub": "A from-the-source handbook that turns <code>ollama/ollama</code> into something you "
               "genuinely understand — the <b>scheduler</b> that decides what fits on which GPU, the "
               "<b>runner</b> it keeps alive, <code>Modelfiles</code> and GGUF, the two inference backends "
               "(<b>llama.cpp</b> over cgo and a native <b>Go engine</b>), the KV cache, and hardware "
               "offload. Hands-on, source-grounded, run live against your own <code>ollama serve</code>.",
        "chips": ["9 chapters · 1 flagship", f"pinned <b>{PINNED}</b>",
                  "labs you run with <b>ollama &amp; curl</b>",
                  "bridges <b>QCS605 · Hexagon DSP · edge AI</b>"],
        "cta_start": "Start with Chapter 0 →",
        "cta_flagship": "Jump to the flagship ★",
        "label_curriculum": "The curriculum — depth weighted toward the scheduler",
        "label_howto": "How to use this book",
        "how_to_use": [
            {"kicker": "METHOD", "h3": "Read with the source open",
             "p": f"Every chapter cites exact <code>file:line</code> locations in a local clone pinned to "
                  f"{PINNED}. Keep <code>../ollama</code> open beside each page. Each chapter ends with "
                  f"checkpoint questions and a “Connect to your past” sidebar tying Ollama back to your "
                  f"<b>QCS605 / Hexagon DSP</b> edge-inference work — on-device serving, accelerator "
                  f"offload, and runtime scheduling."},
            {"kicker": "SHAPE", "h3": "Why → model → source → lab",
             "p": "Concept, then a mental model + diagram, then a guided source read, then a hands-on lab "
                  "you run with <code>ollama</code> and <code>curl</code> with a stated expected result."},
        ],
        "footer_note": "",
        "handbook_sub": f"The complete book in one file — the model scheduler and runner lifecycle, "
                        f"Modelfiles and GGUF, the two inference backends (llama.cpp over cgo and the native "
                        f"Go engine), the KV cache, and GPU/accelerator offload. Grounded in "
                        f"<code>{UPSTREAM_NAME}</code> @ <code>{PINNED}</code>. Use the rail to jump; press "
                        f"the printer icon to save as PDF.",
        "ui": _UI_EN,
    },
    "vi": {
        "brand": "Ollama Internals Handbook",
        "landing_title": "Ollama Internals Handbook · Đọc Ollama v0.30.8 từ source",
        "meta_description": "Cuốn sách đọc thẳng từ source về internals của Ollama — scheduler và vòng "
                            "đời runner, Modelfile, manifest và GGUF, hai inference backend (llama.cpp qua "
                            "cgo và native Go engine), KV cache, và offload GPU/accelerator.",
        "kicker": "● Ollama v0.30.8 · Go · đọc từ source",
        "h1": "Hiểu cái model server,<br>không chỉ chạy nó.",
        "sub": "Một cuốn sách đọc thẳng từ source, biến <code>ollama/ollama</code> thành thứ bạn thực sự "
               "hiểu — <b>scheduler</b> quyết định cái gì vừa GPU nào, <b>runner</b> mà nó giữ sống, "
               "<code>Modelfiles</code> và GGUF, hai inference backend (<b>llama.cpp</b> qua cgo và một "
               "native <b>Go engine</b>), KV cache, và hardware offload. Thực hành, neo vào source, chạy "
               "trực tiếp trên chính <code>ollama serve</code> của bạn.",
        "chips": ["9 chương · 1 flagship", f"pinned <b>{PINNED}</b>",
                  "lab bạn chạy với <b>ollama &amp; curl</b>",
                  "bắc cầu <b>QCS605 · Hexagon DSP · edge AI</b>"],
        "cta_start": "Bắt đầu từ Chương 0 →",
        "cta_flagship": "Nhảy tới chương flagship ★",
        "label_curriculum": "Lộ trình — chiều sâu dồn vào scheduler",
        "label_howto": "Dùng cuốn sách này thế nào",
        "how_to_use": [
            {"kicker": "PHƯƠNG PHÁP", "h3": "Đọc với source mở sẵn bên cạnh",
             "p": f"Mỗi chương trích dẫn chính xác vị trí <code>file:line</code> trong một bản clone local "
                  f"đã pin ở {PINNED}. Hãy mở <code>../ollama</code> bên cạnh từng trang. Cuối mỗi chương "
                  f"là các câu hỏi checkpoint và một sidebar “Connect to your past” nối Ollama trở lại công "
                  f"việc edge-inference trên <b>QCS605 / Hexagon DSP</b> của bạn — serving on-device, "
                  f"accelerator offload, và scheduling runtime."},
            {"kicker": "CẤU TRÚC", "h3": "Vì sao → mental model → source → lab",
             "p": "Khái niệm trước, rồi tới mental model kèm diagram, rồi một lượt đọc source có dẫn đường, "
                  "rồi một lab bạn tự chạy với <code>ollama</code> và <code>curl</code> với kết quả mong "
                  "đợi được nói rõ."},
        ],
        "footer_note": "",
        "handbook_sub": f"Trọn cuốn sách trong một file — scheduler và vòng đời runner, Modelfile và GGUF, "
                        f"hai inference backend (llama.cpp qua cgo và native Go engine), KV cache, và "
                        f"offload GPU/accelerator. Neo vào <code>{UPSTREAM_NAME}</code> @ <code>{PINNED}"
                        f"</code>. Dùng thanh rail để nhảy chương; bấm icon máy in để lưu PDF.",
        "ui": _UI_VI,
    },
}
