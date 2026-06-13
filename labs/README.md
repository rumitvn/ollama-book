# Labs

Hands-on counterparts to each chapter. You run them against **your own installed `ollama serve`** beside
the pinned clone in `../ollama`. Most labs are "make a request, read the daemon's debug log, observe" — the
daemon and its scheduler *are* the subject of this book, so watching them decide is the lab. Many use
`OLLAMA_DEBUG=1` so you can see fitting, placement, eviction, and the runner subprocess narrate themselves.

> The labs do **not** require building Ollama from source. Install the normal Ollama package, run
> `ollama serve`, and point the labs at `localhost:11434`. The source clone (`../ollama`, pinned to
> `v0.30.8`) is for reading and `grep`; the installed daemon is for running the labs.

## What's here

- **`dev-baseline.md`** — the baseline template you fill in once during Chapter 0 (your OS/accelerator, the
  pin SHA, the green-build result, your first trace) and reference throughout.
- **`ollama-hello/`** — a minimal runnable artifact: a tiny `Modelfile`, a `chat.sh` curl script, and a
  README mapping each call to the chapter that explains it. It's the artifact several later labs build on.

## How labs work

Each chapter ends with a lab and tells you to record results in a `labN-*.md` file here (e.g.
`lab3-scheduler.md`). Create that file, paste the command + its **expected** observation + what you actually
saw, and note any surprise. Those notes are the proof points in the README's progress checklist.

Suggested files (create as you go):

```text
labs/
├── lab0-build.md         # the pin, Go version, green `go build`, first /api/version
├── lab1-trace.md         # ollama ps + ps showing daemon AND llama-server (two processes)
├── lab2-model.md         # the manifest/blob layout + GGUF KV from /api/show
├── lab3-scheduler.md     # keep-alive eviction + VRAM fit/placement for a 2nd model   ← the big one
├── lab4-runner.md        # the llama-server binary + private port + the SSE stream
├── lab5-backends.md      # RegisterBackend never called; ps shows the subprocess
├── lab6-kvcache.md       # ollama ps SIZE at num_ctx 512 vs 8192 + the size formula
├── lab7-hardware.md      # discovered device/library/VRAM + the offload split
└── lab8-pr.md            # a merged PR you read unaided + the re-pin note
```

## Bootstrap the artifact

```bash
# 1. make sure your daemon is up (install Ollama if you haven't)
ollama serve            # or it may already run as a service
curl -s http://localhost:11434/api/version

# 2. pull a small model the labs use
ollama pull llama3.2

# 3. build the tiny custom model from the artifact's Modelfile
cd labs/ollama-hello
ollama create ollama-hello -f Modelfile
./chat.sh "say hi in three words"
```

> The book's `file:line` citations resolve against `../ollama` pinned to **`v0.30.8`**. Your *installed*
> daemon may be a newer version — that's fine for the labs, but if its behavior diverges from a citation,
> that's Chapter 8's "staying current" lesson in action: re-pin and re-verify.
