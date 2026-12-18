# Local inference benchmark

Copy this directory to another PC. Requires Python 3.10+ and a local engine. No pip packages, Docker, SuperHarry2 or model downloads required. Run one at a time from a writable directory.

```powershell
python llama.py
python strata.py
```

Press Enter for defaults. Use r to measure a running local OpenAI-compatible server with /v1/models and /v1/chat/completions. Choose the model ID and record the active engine settings separately. Set BENCH_API_KEY in the environment if needed. Use t for isolated trials. Stop competing servers before tuning to avoid loading two copies into RAM and VRAM. The wizard starts its own server on a temporary loopback port and stops it after each trial. It never changes the active router. Ctrl+C stops the wizard.

## llama.cpp

Use a current llama-server with --fit and --n-cpu-moe. Select the first GGUF shard. On Windows the wizard also looks under %LOCALAPPDATA%/SuperHarry2/qwen4. Use the optional local preset only with the compatible SuperHarry2 build.

- m requests GPU offload with the first N blocks' expert weights pinned to CPU. Start at the detected block count. Lower N by one to try more GPU experts. For the 41-block Qwen4 model try 41, 40, 39 at fixed context. Zero can exhaust VRAM. The block count is a metadata hint. Some blocks may have no experts.
- g adjusts whole GPU layers for dense models or general offload. Increase to request more GPU use.

## Strata

Use [Strata Terminal](https://github.com/Niko1221/Strata/blob/main/docs/TERMINAL_QUICKSTART.md) and a trusted, working local Qwen4 JSON run config with absolute paths and an args array. Verify it first with strata serve --profile PATH --plan --output json. A profile can execute programs. The wizard copies it temporarily, sets --max-context and --expert-cache, and keeps other engine settings. Use a build supporting both flags. Cache size counts GPU expert slots, not layers. Increase gradually. Some profiles or quantizations may be unsupported. Use r for other running models.

## Reading results

Each trial sends a warm-up and then the same deterministic sequence of short arithmetic prompts across engines. CSV files in the current directory include individual rates, output counts and median output tokens per wall-clock second including prompt processing and HTTP. Startup and warm-up are excluded. This measures short requests at a configured context capacity, not full-window performance or pure decode speed. Server caching can affect results. Hold model, prompt template, reasoning, output length and background load constant. Repeat close results. Discard mismatched lengths.

Change is relative to the previous successful trial in this session. Suggestions explore untested neighbors of the fastest observed configuration, prioritizing placement. Choose e to edit either setting or q to finish. On memory errors reduce context or GPU use. No setting is persisted. For cross-engine comparisons use the same workload and compare CSV tok_s values using 100 * (new / baseline - 1).

Run tests with python -m unittest test_wizard from this folder.
