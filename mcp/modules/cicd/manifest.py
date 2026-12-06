from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import platform
import shutil
import subprocess
from typing import Any

from .policy import CIGatePolicy


def _sha256_files(files: list[Path]) -> str:
    h = hashlib.sha256()
    for f in sorted(files, key=lambda p: str(p)):
        if f.is_file():
            h.update(f.name.encode("utf-8"))
            h.update(f.read_bytes())
    return h.hexdigest()


def _detect_tool_version(bin_name: str, args: list[str]) -> dict[str, str]:
    bin_path = shutil.which(bin_name)
    if not bin_path:
        return {"binary": bin_name, "path": "NOT_FOUND", "version": "N/A"}
    try:
        res = subprocess.run([bin_path, *args], capture_output=True, text=True, timeout=15)
        out = ((res.stdout or "") + "\n" + (res.stderr or "")).strip().splitlines()
        first_meaningful = next((l.strip() for l in out if l.strip()), "UNKNOWN")
        return {"binary": bin_name, "path": bin_path, "version": first_meaningful}
    except Exception as e:
        return {"binary": bin_name, "path": bin_path, "version": f"ERROR: {e}"}


def build_cicd_manifest(
    project_dir: Path,
    vendor: str,
    part: str,
    top_module: str,
    policy: CIGatePolicy,
    ip_repo_paths: str = "",
) -> dict[str, Any]:
    """
    Captures a live, immutable toolchain, library, and source-code fingerprint (`cicd_manifest.json`)
    including `input_fingerprint_sha256` for deterministic content-addressable stage caching.
    """
    now_utc = datetime.now(timezone.utc)
    rtl_files = list(project_dir.glob("*.v")) + list(project_dir.glob("*.sv")) + list(project_dir.glob("*.vhd"))
    xdc_files = [f for f in project_dir.rglob("*.xdc") if "build" not in f.parts]
    bd_files = [f for f in project_dir.rglob("*.bd") if "build" not in f.parts]
    tcl_files = [f for f in project_dir.glob("*.tcl")]

    mcp_modules_dir = Path(__file__).resolve().parent.parent
    mcp_scripts = list((mcp_modules_dir / "cicd").rglob("*.py"))
    vendor_dir = mcp_modules_dir / vendor.lower()
    if vendor_dir.is_dir():
        mcp_scripts.extend(vendor_dir.rglob("*.py"))

    vendor_lower = vendor.lower()
    if vendor_lower == "xilinx":
        primary_tool = _detect_tool_version("vivado", ["-version"])
    elif vendor_lower in ("altera", "intel"):
        primary_tool = _detect_tool_version("quartus_sh", ["--version"])
    elif vendor_lower == "yosys":
        primary_tool = _detect_tool_version("yosys", ["-V"])
    else:
        primary_tool = {"binary": vendor, "path": "CUSTOM", "version": "UNKNOWN"}

    aux_tools = {
        "verilator": _detect_tool_version("verilator", ["--version"]),
        "python": {"binary": "python3", "version": platform.python_version()},
    }

    ip_repos_info = []
    for raw_repo in [r.strip() for r in ip_repo_paths.split(",") if r.strip()]:
        repo_path = (project_dir / raw_repo).resolve()
        if repo_path.is_dir():
            comp_xmls = list(repo_path.rglob("component.xml"))
            ip_repos_info.append(
                {
                    "path": raw_repo,
                    "ip_cores_count": len(comp_xmls),
                    "catalog_sha256": _sha256_files(comp_xmls),
                }
            )

    scripts_sha = _sha256_files(mcp_scripts)
    rtl_sha = _sha256_files(rtl_files)
    xdc_sha = _sha256_files(xdc_files)
    bd_sha = _sha256_files(bd_files)
    user_tcl_sha = _sha256_files(tcl_files)

    # Deterministic composite fingerprint across all sources, IP repos, EDA version, scripts & policy
    composite_payload = {
        "vendor": vendor_lower,
        "eda_version": primary_tool.get("version", ""),
        "scripts_sha256": scripts_sha,
        "part": part,
        "top_module": top_module,
        "rtl_sha256": rtl_sha,
        "xdc_sha256": xdc_sha,
        "bd_sha256": bd_sha,
        "user_tcl_sha256": user_tcl_sha,
        "ip_repositories": ip_repos_info,
        "gate_policy": policy.to_dict(),
    }
    input_fingerprint = hashlib.sha256(
        json.dumps(composite_payload, sort_keys=True).encode("utf-8")
    ).hexdigest()

    run_id = f"{now_utc.strftime('%Y%m%d_%H%M%S')}_{input_fingerprint[:8]}"
    return {
        "run_id": run_id,
        "timestamp_utc": now_utc.isoformat(),
        "input_fingerprint_sha256": input_fingerprint,
        "host": {
            "os": f"{platform.system()} {platform.release()}",
            "arch": platform.machine(),
        },
        "toolchain": {
            "vendor": vendor_lower,
            "primary_eda": primary_tool,
            "auxiliary_tools": aux_tools,
            "mcp_pipeline_scripts_sha256": scripts_sha,
        },
        "project_sources": {
            "target_part": part,
            "top_module": top_module,
            "rtl_files_count": len(rtl_files),
            "rtl_sha256": rtl_sha,
            "xdc_sha256": xdc_sha,
            "bd_sha256": bd_sha,
            "user_tcl_sha256": user_tcl_sha,
            "ip_repositories": ip_repos_info,
        },
        "gate_policy": policy.to_dict(),
        "stages": [],
    }


def load_previous_manifest(project_dir: Path) -> dict[str, Any] | None:
    manifest_path = project_dir / "build" / "cicd_manifest.json"
    if not manifest_path.is_file():
        return None
    try:
        return json.loads(manifest_path.read_text(encoding="utf-8"))
    except Exception:
        return None


def verify_stage_artifacts(project_dir: Path, stage_num: int, top_module: str) -> bool:
    """Verifies that expected physical build artifacts for a cached stage still exist on disk."""
    build_dir = project_dir / "build"
    if stage_num == 1:
        return True
    if stage_num == 2:
        return (build_dir / "post_synth.dcp").is_file()
    if stage_num == 3:
        return (build_dir / "post_route.dcp").is_file()
    if stage_num == 4:
        return (build_dir / f"{top_module}.bit").is_file()
    return False


def save_cicd_manifest(project_dir: Path, manifest: dict[str, Any]) -> Path:
    build_dir = project_dir / "build"
    build_dir.mkdir(parents=True, exist_ok=True)
    manifest_path = build_dir / "cicd_manifest.json"
    manifest_path.write_text(json.dumps(manifest, indent=2), encoding="utf-8")
    return manifest_path


def append_cicd_history(project_dir: Path, manifest: dict[str, Any], overall_pass: bool) -> Path:
    """Appends a compact single-line QoR history record to `build/cicd_history.jsonl`."""
    build_dir = project_dir / "build"
    build_dir.mkdir(parents=True, exist_ok=True)
    history_path = build_dir / "cicd_history.jsonl"
    record = {
        "run_id": manifest["run_id"],
        "timestamp_utc": manifest["timestamp_utc"],
        "overall_pass": overall_pass,
        "input_fingerprint_sha256": manifest["input_fingerprint_sha256"],
        "eda_version": manifest["toolchain"]["primary_eda"].get("version", ""),
        "stages": [
            {
                "stage": s["stage"],
                "passed": s["passed"],
                "cached": s.get("cached", False),
                "duration_sec": s["duration_sec"],
                "metrics": s.get("metrics", {}),
            }
            for s in manifest.get("stages", [])
        ],
    }
    with open(history_path, "a", encoding="utf-8") as f:
        f.write(json.dumps(record) + "\n")
    return history_path
