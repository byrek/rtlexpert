from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import platform
import shutil
import subprocess
from typing import Any

from .policy import CIGatePolicy

_WRAPPER_TIMESTAMP_PREFIXES = (
    "//Date",
    "//Host",
    "//Command",
    "--Date",
    "--Host",
    "--Command",
)


def _sha256_single_file(file_path: Path) -> str:
    if not file_path.is_file():
        return ""
    h = hashlib.sha256()
    with open(file_path, "rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def _sha256_files(files: list[Path]) -> str:
    h = hashlib.sha256()
    for f in sorted(files, key=lambda p: str(p)):
        if f.is_file():
            h.update(f.name.encode("utf-8"))
            if f.name.endswith("_wrapper.v") or f.name.endswith("_wrapper.vhd"):
                lines = [
                    line
                    for line in f.read_text(encoding="utf-8", errors="ignore").splitlines()
                    if not line.lstrip().startswith(_WRAPPER_TIMESTAMP_PREFIXES)
                ]
                h.update("\n".join(lines).encode("utf-8"))
            else:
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
    Never silently ignores missing IP repositories.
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
        if not repo_path.is_dir():
            ip_repos_info.append(
                {
                    "path": raw_repo,
                    "status": "MISSING_DIRECTORY",
                    "ip_cores_count": 0,
                    "catalog_sha256": "",
                }
            )
        else:
            comp_xmls = list(repo_path.rglob("component.xml"))
            ip_repos_info.append(
                {
                    "path": raw_repo,
                    "status": "OK" if comp_xmls else "EMPTY_NO_COMPONENT_XML",
                    "ip_cores_count": len(comp_xmls),
                    "catalog_sha256": _sha256_files(comp_xmls),
                }
            )

    scripts_sha = _sha256_files(mcp_scripts)
    rtl_sha = _sha256_files(rtl_files)
    xdc_sha = _sha256_files(xdc_files)
    bd_sha = _sha256_files(bd_files)
    user_tcl_sha = _sha256_files(tcl_files)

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
def compute_stage_artifact_hashes(project_dir: Path, stage_num: int, top_module: str) -> dict[str, str]:
    """Computes SHA-256 checksums of physical build artifacts produced by `stage_num`."""
    build_dir = project_dir / "build"
    candidates: list[Path] = []
    if stage_num == 2:
        candidates = [build_dir / "post_synth.dcp"]
    elif stage_num == 3:
        candidates = [build_dir / "post_route.dcp"]
    elif stage_num == 4:
        candidates = [
            build_dir / f"{top_module}.bit",
            build_dir / f"{top_module}.bin",
            build_dir / f"{top_module}.xsa",
            build_dir / "recreate_project.tcl",
        ]

    hashes: dict[str, str] = {}
    for p in candidates:
        if p.is_file():
            hashes[p.name] = _sha256_single_file(p)
    return hashes


def find_cached_stages(
    project_dir: Path,
    input_fingerprint: str,
) -> tuple[str, dict[str, dict[str, Any]]]:
    """
    Searches `build/cicd_manifest.json` and `build/cicd_history.jsonl` (newest first)
    for matching `input_fingerprint` runs and collects the latest passed entry per stage.
    """
    candidates: list[dict[str, Any]] = []
    manifest_path = project_dir / "build" / "cicd_manifest.json"
    if manifest_path.is_file():
        try:
            candidates.append(json.loads(manifest_path.read_text(encoding="utf-8")))
        except Exception:
            pass

    history_path = project_dir / "build" / "cicd_history.jsonl"
    if history_path.is_file():
        try:
            raw_lines = [l.strip() for l in history_path.read_text(encoding="utf-8").splitlines() if l.strip()]
            for line in reversed(raw_lines):
                candidates.append(json.loads(line))
        except Exception:
            pass

    matched_run_id = ""
    passed_stages: dict[str, dict[str, Any]] = {}
    for entry in candidates:
        if entry.get("input_fingerprint_sha256") != input_fingerprint:
            continue
        if not matched_run_id:
            matched_run_id = entry.get("run_id", "previous_run")
        for st in entry.get("stages", []):
            name = st.get("stage", "")
            if name and st.get("passed") is True and name not in passed_stages:
                passed_stages[name] = st
    return matched_run_id, passed_stages


def verify_stage_artifacts(
    project_dir: Path,
    stage_num: int,
    top_module: str,
    expected_hashes: dict[str, str] | None = None,
) -> bool:
    """
    Strictly verifies both physical existence and SHA-256 integrity of build artifacts
    for a cached stage. Never allows a cache hit when expected artifact hashes are missing
    or mismatched.
    """
    build_dir = project_dir / "build"
    if stage_num == 1:
        return True

    required: list[Path] = []
    if stage_num == 2:
        required = [build_dir / "post_synth.dcp"]
    elif stage_num == 3:
        required = [build_dir / "post_route.dcp"]
    elif stage_num == 4:
        required = [build_dir / f"{top_module}.bit"]
    else:
        return False

    for req in required:
        if not req.is_file():
            return False

    if not expected_hashes:
        return False

    for fname, expected_sha in expected_hashes.items():
        fpath = build_dir / fname
        if not expected_sha or not fpath.is_file() or _sha256_single_file(fpath) != expected_sha:
            return False

    return True


def save_cicd_manifest(project_dir: Path, manifest: dict[str, Any]) -> Path:
    build_dir = project_dir / "build"
    build_dir.mkdir(parents=True, exist_ok=True)
    manifest_path = build_dir / "cicd_manifest.json"
    manifest_path.write_text(json.dumps(manifest, indent=2), encoding="utf-8")
    return manifest_path


def append_cicd_history(project_dir: Path, manifest: dict[str, Any], overall_pass: bool) -> Path:
    """Appends a compact single-line QoR history record to `build/cicd_history.jsonl` (append-only)."""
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
                "artifact_sha256": s.get("artifact_sha256", {}),
            }
            for s in manifest.get("stages", [])
        ],
    }
    with open(history_path, "a", encoding="utf-8") as f:
        f.write(json.dumps(record) + "\n")
    return history_path
