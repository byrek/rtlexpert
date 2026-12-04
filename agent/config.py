# config.py - CHUNK 1
import os
from pathlib import Path


# =====================================================================
# 1. LOCAL AI CONTEXT MACHINE (DYNAMIC MULTI-SERVER ORCHESTRATION REGISTER)
# =====================================================================

# Path to your local repository with models:
MODELS_ROOT = Path("/opt/ai-models/GGUF")

# Path to your llama-server. If it's installed in system, it's ok to leave it as below:
LLAMA_SERVER_BIN = "llama-server"

HARDWARE_MODEL_REGISTRY = {
    "agent_goose": {
        "model_path": MODELS_ROOT / "GLM-4.7-Flash.Q8.gguf",
        "lora_path": MODELS_ROOT / "glm47-rtl-sft-dpo/glm47-rtl-sft-dpo-final.gguf",    
        "lora_scale": 1.0,   # set scaling to none if you don't use LoRA
        "port": 18473,
        "url": "http://localhost:18473/v1/chat/completions",
        "args": [
            "--jinja",
            "-c", "50000",
            "-fa", "on",
            "-np", "1",
            "--host", "0.0.0.0",
            "--port","18473",
            "--repeat-penalty","1.0",
            "--dry-multiplier", "0.8",
            "--dry-base", "1.75",
            "--dry-allowed-length", "8",
            "--reasoning-budget", "4096",
#            "--chat-template-kwargs", "{\"enable_thinking\":false}", 
            "--temp",   "0.2",
            "--top-p",  "1.0",
            "--min-p",  "0.01",
            "-to",      "30",
            "-n",       "32000",
            "--slots"
        ]
    }
}


# LLM watchdog
LLM_TIMEOUT = 5 * 60.0  # 5 minute timeout

# Enforce strict Air-Gapped/Offline execution guards
os.environ["HF_HUB_OFFLINE"] = "1"
os.environ["TRANSFORMERS_OFFLINE"] = "1"

