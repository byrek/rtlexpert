# Paths
Prior you call an agent, you must source the following first:
```
$source /path/to/Python venv/bin/activate
$source /path/to/Vivado/settings64.sh
```

## Local LLM Server & Goose Agent Setup

### 1. Starting the Local LLM Backend (`llama-server`)

The agent runs against a local `llama.cpp` (`llama-server`) instance managed by the orchestrator script.
The script can be  easily expanded to another models that the MCP tools might reuqire in the future. Keeping the llama-server instance running prevents cold start delays.

#### Model & Server Configuration (`config.py`)
* **Base Model:** `/path/to/your/model/GLM-4.7-Flash.Q8.gguf`
* **LoRA Adapter:** `/path/to/your/lora/adapter/glm47-rtl-sft-dpo/glm47-rtl-sft-dpo-final.gguf` (set `lora_path: None` to run the unadapted base model)
* **Endpoint & Port:** `0.0.0.0:18473` (`http://localhost:18473/v1/chat/completions`)
* **Inference Parameters:**
  * Context size (`-c`): `50000` tokens (matches Goose's `40000` limit with headroom)
  * Max generation (`-n`): `32000` tokens
  * Reasoning budget (`--reasoning-budget`): `4096` tokens
  * Sampling: `--temp 0.2`, `--top-p 1.0`, `--min-p 0.01`, `--dry-multiplier 0.8`
  * Flash Attention (`-fa on`) and `--jinja` tool-calling template enabled
* **Offline Guard:** `HF_HUB_OFFLINE=1` and `TRANSFORMERS_OFFLINE=1` enforce air-gapped local execution.

#### LoRA Adapter
The LoRA adaper I'm using improves the GLM 4.7 Flash coding capabilities with SystemVerilog. You can download it from:
[https://huggingface.co/hardwarehax/glm47-flash-rtl-sft-dpo-lora](https://huggingface.co/hardwarehax/glm47-flash-rtl-sft-dpo-lora)

It just removes some annoying model behavior that results in wasting tokens & time.

#### Launch Command
Start the `agent_goose` node in a dedicated terminal before launching Goose:

```bash
python3 <path_to_orchestrator_script>.py agent_goose
```

The orchestrator spawns `llama-server`, attaches the LoRA adapter, and polls (up to 10 minutes) until the model is loaded and ready. Keep this terminal running in the background (press `Ctrl+C` to gracefully shut down the server).

---

### 2. Goose Agent Configuration (`~/.config/goose/config.yaml`)

Connect **Goose** to both the local LLM endpoint (`port 18473`) and the RTL verification MCP server (`rtl-expert`):

```yaml
extensions:
  rtl-expert:
    name: RTL Expert
    type: stdio
    enabled: true
    cmd: /bin/bash
    args:
      - -c
      - /path/to/your/venv/bin/python3 /path/to/rtlexpert/mcp/server.py run --active 2> /path/to/rtlexpert/rtlcode_debug.log
    timeout: 6000
    description: Toolkit for agentic work with FPGA/SoC platforms
    envs:
      PYTHONPATH: /path/to/rtlexpert/mcp

GOOSE_TELEMETRY_ENABLED: false
OPENAI_HOST: localhost:18473
OPENAI_TIMEOUT: '600'
OPENAI_BASE_URL: http://127.0.0.1:18473/v1
GOOSE_AUTO_COMPACT_THRESHOLD: 0.0
GOOSE_CONTEXT_LIMIT: 40000

providers:
  openai:
    enabled: true
    model: GLM-4.7-Flash.Q8.gguf
    configured: true
```

#### Key Settings Breakdown
* **`extensions.rtl-expert`**: Registers the MCP server via `stdio`, redirects `stderr` diagnostics to `rtlexpert_debug.log`, sets a `6000s` tool timeout for long RTL simulations, and exports `PYTHONPATH`.
* **`OPENAI_BASE_URL` & `OPENAI_HOST`**: Points Goose's OpenAI-compatible client directly to the local `llama-server` on port `18473`.
* **`OPENAI_TIMEOUT: '600'`**: Allows up to 10 minutes per LLM turn for deep reasoning and large SystemVerilog/Verilog outputs.
* **`GOOSE_CONTEXT_LIMIT: 40000`** & **`GOOSE_AUTO_COMPACT_THRESHOLD: 0.0`**: Keeps the full 40k context active without auto-compaction so compiler traces and VCD waveform tables are preserved across verification loops.

---

### 3. Verification

1. Ensure the orchestrator terminal shows `[✓ SUCCESS] Node [AGENT_GOOSE] is HEALTHY and listening on port 18473!`.
2. Launch Goose in a second terminal and run:
   ```text
   show mcp tools
   ```
3. Verify that **`rtlexpert__(tools)`** are listed and ready.
