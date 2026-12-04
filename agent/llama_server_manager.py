import sys
import subprocess
import time
from pathlib import Path
import urllib.request
import json
from urllib.error import URLError

CURRENT_DIR = Path(__file__).resolve().parent      
PROJECT_ROOT = CURRENT_DIR.parent               

if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

import config

def build_server_command(model_key: str, spec: dict) -> list[str]:
    """Spawns the raw command line matrix for llama-server."""
    binary_path = getattr(config, "LLAMA_SERVER_BIN", "llama-server")
    model_path = str(spec.get("model_path", ""))
    port = spec.get("port", 8080)

    cmd = [
        binary_path,
        "-m", model_path,
        "--port", str(port),
        "--host", "0.0.0.0"
    ]

    lora_path = spec.get("lora_path")
    if lora_path:
        lora_file = Path(lora_path)
        if not lora_file.is_file():
            print(f"[❌ CRITICAL FAILURE] Node [{model_key}] missing LoRA adapter file: {lora_file}", file=sys.stderr)
            sys.exit(1)
        lora_scale = spec.get("lora_scale", 1.0)
        if lora_scale is not None and float(lora_scale) != 1.0:
            cmd.extend(["--lora-scaled", f"{lora_file}:{lora_scale}"])
        else:
            cmd.extend(["--lora", str(lora_file)])

    custom_args = spec.get("args", [])
    if isinstance(custom_args, list):
        cmd.extend(custom_args)
    elif isinstance(custom_args, str):
        cmd.extend(custom_args.split())

    return cmd


def wait_for_server_health(port: int, timeout: int = 60) -> bool:
    url = f"http://127.0.0.1:{port}/health"
    start_time = time.time()
    
    print(f"⏳ [HEALTH CHECK] Waiting for node to become responsive on port {port}...")
    
    while time.time() - start_time < timeout:
        try:
            with urllib.request.urlopen(url, timeout=1) as response:
                if response.status == 200:
                    data = json.loads(response.read().decode())
                    if data.get("status") == "ok":
                        return True
        except (URLError, ConnectionError, json.JSONDecodeError):
            pass
        
        time.sleep(1.0)
        
    return False

def launch_server_node(model_key: str, spec: dict):
    """Uruchamia podproces llama-server bez blokowania bufora logów."""
    cmd = build_server_command(model_key, spec)
    port = spec.get("port", 8080)
    
    print("=" * 95)
    print(f"🎬 ORCHESTRATOR: Spawning asynchronous subprocess node for [{model_key.upper()}]")
    print("=" * 95)
    print(f"Target Port : {port}")
    print(f"Command     : {' '.join(cmd)}\n")
    process = subprocess.Popen(
        cmd,
        text=True
    )

    # 1. Szybka weryfikacja czy proces nie wywalił się natychmiast (np. brak pliku binarnego)
    time.sleep(0.5)
    if process.poll() is not None:
        print(f"[❌ CRITICAL FAILURE] Node [{model_key}] crashed immediately on startup (Exit code: {process.returncode})!")
        sys.exit(1)

    # 2. Dynamiczne sprawdzanie statusu (odpowiednik curl)
    if not wait_for_server_health(port, timeout=10*60):
        print(f"[❌ CRITICAL FAILURE] Node [{model_key}] did not become healthy within timeout!")
        if process.poll() is not None:
            print(f"Server process already terminated with exit code: {process.returncode}")
        else:
            print("⚠️ Server is still running but unresponsive or stuck loading the model. Terminating...")
            process.terminate()
        sys.exit(1)
        
    print(f"[✓ SUCCESS] Node [{model_key.upper()}] is HEALTHY and listening on port {port}!\n")
    return process

def main():
    if not hasattr(config, "HARDWARE_MODEL_REGISTRY"):
        print("[❌ ERROR] Missing HARDWARE_MODEL_REGISTRY inside config.py", file=sys.stderr)
        sys.exit(1)

    registry = config.HARDWARE_MODEL_REGISTRY
    args = sys.argv[1:]
    target_keys = args if args else list(registry.keys())

    active_processes = []
    
    try:
        for key in target_keys:
            if key in registry:
                proc = launch_server_node(key, registry[key])
                active_processes.append((key, proc))
            else:
                print(f"[⚠️ WARN] Requested node key '{key}' not found in registry cluster config.", file=sys.stderr)

        if active_processes:
            print("=" * 95)
            print(f"🚀 All {len(active_processes)} requested AI engine cluster nodes are running in the background.")
            print("   Press CTRL+C to terminate the manager process and stop all sub-servers.")
            print("=" * 95)
            
            while True:
                for name, proc in active_processes:
                    if proc.poll() is not None:
                        print(f"[🔥 MONITOR WARNING] Node [{name}] has unexpectedly terminated with code {proc.returncode}!", file=sys.stderr)
                        active_processes.remove((name, proc))
                time.sleep(5)
                
    except KeyboardInterrupt:
        print("\n[⚙️ ORCHESTRATOR TERMINATION] Intercepted SIGINT. Shutting down all spawned sub-servers smoothly...", file=sys.stderr)
        for name, proc in active_processes:
            print(f"  -> Terminating process worker node: [{name}]", file=sys.stderr)
            proc.terminate()
            proc.wait()
        print("[✓ DONE] All background server resources successfully released.", file=sys.stderr)

if __name__ == "__main__":
    main()
