from pathlib import Path
from typing import Any
import json

from path_utils import rel_path, resolve_llm_path
from .adapters import get_toolchain_adapter
from .adapters.base import GateStageResult
from .manifest import (
    append_cicd_history,
    build_cicd_manifest,
    load_previous_manifest,
    save_cicd_manifest,
    verify_stage_artifacts,
)
from .policy import CIGatePolicy

def cicd_get_status(
    work_dir: str = ".",
    start_index: int | None = None,
    page_size: int = 5,
    include_raw_records: bool = True,
) -> str:
    """
    (Layer-2 Vendor-Agnostic CI/CD Status & Paginated History Reader):
    Inspects `build/cicd_manifest.json` and paginates `build/cicd_history.jsonl` in slices of
    `page_size` (defaults to 5 records: the latest 5 when `start_index` is None, or records
    `start_index .. start_index + page_size - 1` when `start_index` is provided, e.g., 0 -> 0..4,
    10 -> 10..14) so an agent can bisect historical regressions without flooding the context window.
    """
    if page_size < 1 or page_size > 25:
        return f"STATUS: ERROR - `page_size` must be between 1 and 25, got {page_size}."
    if start_index is not None and start_index < 0:
        return f"STATUS: ERROR - `start_index` must be >= 0, got {start_index}."

    project_dir = resolve_llm_path(work_dir)
    if not project_dir.is_dir():
        return f"STATUS: ERROR - Working directory does not exist: {work_dir}"

    build_dir = project_dir / "build"
    manifest_file = build_dir / "cicd_manifest.json"
    history_file = build_dir / "cicd_history.jsonl"

    if not manifest_file.is_file():
        return "STATUS: ERROR - No `build/cicd_manifest.json` found. Run `cicd_run_pipeline` first."

    m = json.loads(manifest_file.read_text(encoding="utf-8"))
    eda = m.get("toolchain", {}).get("primary_eda", {})
    src = m.get("project_sources", {})

    lines = [
        f"STATUS: PASS - Latest CI/CD Run: {m.get('run_id')} ({m.get('timestamp_utc', '')})",
        f"Toolchain: {eda.get('version', 'N/A')} | Fingerprint: {m.get('input_fingerprint_sha256', '')[:16]}...",
        f"Sources SHA-256: RTL={src.get('rtl_sha256', '')[:12]} | XDC={src.get('xdc_sha256', '')[:12]} | BD={src.get('bd_sha256', '')[:12]}",
        "Latest Stages:",
    ]
    for st in m.get("stages", []):
        tag = "CACHED PASS" if st.get("cached") else ("PASS" if st.get("passed") else "FAIL")
        lines.append(f"  - [{tag}] {st['stage']} ({st['duration_sec']}s): {st.get('summary', '')}")

    if history_file.is_file():
        raw_lines = [l.strip() for l in history_file.read_text(encoding="utf-8").splitlines() if l.strip()]
        total = len(raw_lines)
        if start_index is None:
            s_idx = max(0, total - page_size)
            e_idx = total
        else:
            s_idx = min(start_index, total)
            e_idx = min(s_idx + page_size, total)

        lines.append(f"CI/CD History (records [{s_idx}..{max(s_idx, e_idx - 1)}] of {total} total):")
        for idx_offset, raw_rec in enumerate(raw_lines[s_idx:e_idx]):
            abs_idx = s_idx + idx_offset
            rec = json.loads(raw_rec)
            verdict = "PASS" if rec.get("overall_pass") else "FAIL"
            wns = whs = pwr = temp = "-"
            for st in rec.get("stages", []):
                mtx = st.get("metrics", {})
                if "wns_ns" in mtx:
                    wns = f"{mtx['wns_ns']}ns"
                if "whs_ns" in mtx:
                    whs = f"{mtx['whs_ns']}ns"
                if "total_power_w" in mtx:
                    pwr = f"{mtx['total_power_w']}W"
                if "junction_temp_c" in mtx:
                    temp = f"{mtx['junction_temp_c']}C"
            lines.append(
                f"  #{abs_idx} {rec.get('run_id')} [{verdict}] | WNS={wns} | WHS={whs} | Power={pwr} | Temp={temp}"
            )
            if include_raw_records:
                lines.append(f"      RAW: {raw_rec}")

    return "\n".join(lines)[:6000]


def cicd_run_pipeline(
    work_dir: str = ".",
    vendor: str = "xilinx",
    top_module: str = "",
    part: str = "",
    xdc_filename: str = "",
    max_stage: int = 3,
    run_sim: bool = False,
    export_xsa: bool = False,
    ip_repo_paths: str = "",
    stop_on_fail: bool = True,
    force_rerun: bool = False,
) -> str:
    """
    (Layer-2 Vendor-Agnostic CI/CD Orchestrator with Content-Addressable Smart Cache):
    Executes staged FPGA/SoC CI/CD gates (Stage 1..4), skips previously passed stages when
    the live SHA-256 input fingerprint (`sources + IP repos + EDA version + scripts + policy`)
    and on-disk `.dcp`/`.bit` artifacts are unchanged (unless `force_rerun=True`), records
    provenance in `build/cicd_manifest.json`, and appends QoR metrics to `build/cicd_history.jsonl`.
    """
    if max_stage < 1 or max_stage > 4:
        return f"STATUS: ERROR - `max_stage` must be between 1 and 4, got {max_stage}."

    clean_top = top_module.strip()
    clean_part = part.strip()
    if max_stage >= 2 and (not clean_top or not clean_part):
        return "STATUS: ERROR - `top_module` and `part` are required when `max_stage >= 2`."

    project_dir = resolve_llm_path(work_dir)
    if not project_dir.is_dir():
        return f"STATUS: ERROR - Working directory does not exist: {work_dir}"

    policy = CIGatePolicy.from_file_or_defaults(project_dir)
    try:
        adapter = get_toolchain_adapter(vendor)
    except ValueError as e:
        return f"STATUS: ERROR - {e}"

    if hasattr(adapter, "policy"):
        adapter.policy = policy

    prev_manifest = None if force_rerun else load_previous_manifest(project_dir)
    manifest = build_cicd_manifest(
        project_dir=project_dir,
        vendor=vendor,
        part=clean_part,
        top_module=clean_top,
        policy=policy,
        ip_repo_paths=ip_repo_paths,
    )

    prev_stages_by_name: dict[str, dict[str, Any]] = {}
    if (
        prev_manifest
        and prev_manifest.get("input_fingerprint_sha256") == manifest["input_fingerprint_sha256"]
    ):
        for st in prev_manifest.get("stages", []):
            if st.get("passed") is True:
                prev_stages_by_name[st["stage"]] = st

    stage_results: list[tuple[GateStageResult, bool]] = []
    overall_pass = True

    stage_plan = [
        (1, "stage1_lint_sim", lambda: adapter.run_stage1_lint_sim(work_dir=work_dir, xdc_filename=xdc_filename, run_sim=run_sim)),
        (2, "stage2_synth_structural", lambda: adapter.run_stage2_synth_structural(work_dir=work_dir, top_module=clean_top, part=clean_part, xdc_filename=xdc_filename)),
        (3, "stage3_pnr_signoff", lambda: adapter.run_stage3_pnr_signoff(work_dir=work_dir, xdc_filename=xdc_filename)),
        (4, "stage4_release_artifacts", lambda: adapter.run_stage4_release_artifacts(work_dir=work_dir, top_module=clean_top, export_xsa=export_xsa)),
    ]

    for stage_num, stage_name, stage_fn in stage_plan:
        if stage_num > max_stage:
            break

        cached_entry = prev_stages_by_name.get(stage_name)
        if cached_entry and verify_stage_artifacts(project_dir, stage_num, clean_top):
            res = GateStageResult(
                stage_name=stage_name,
                passed=True,
                duration_sec=0.0,
                summary=f"CACHED PASS (unchanged inputs & artifacts since {prev_manifest.get('run_id', 'previous run')})",
                metrics=cached_entry.get("metrics", {}),
            )
            is_cached = True
        else:
            res = stage_fn()
            is_cached = False

        stage_results.append((res, is_cached))
        manifest["stages"].append(
            {
                "stage": res.stage_name,
                "passed": res.passed,
                "cached": is_cached,
                "duration_sec": res.duration_sec,
                "summary": res.summary,
                "metrics": res.metrics,
            }
        )
        if not res.passed:
            overall_pass = False
            if stop_on_fail:
                break

    manifest_path = save_cicd_manifest(project_dir, manifest)
    history_path = append_cicd_history(project_dir, manifest, overall_pass)
    primary_eda = manifest["toolchain"]["primary_eda"]

    lines = [
        f"STATUS: {'PASS' if overall_pass else 'FAIL'} - CI/CD Pipeline ({vendor.upper()}, stages 1..{max_stage}) finished.",
        f"Run ID: {manifest['run_id']} | Fingerprint: {manifest['input_fingerprint_sha256'][:16]}...",
        f"Manifest: {rel_path(manifest_path, project_dir)} | History: {rel_path(history_path, project_dir)}",
        f"Toolchain: {primary_eda.get('version', 'UNKNOWN')} ({primary_eda.get('path', '')})",
        "Stage Results:",
    ]
    for r, is_cached in stage_results:
        badge = "CACHED PASS" if is_cached else ("PASS" if r.passed else "FAIL")
        lines.append(f"  - [{badge}] {r.stage_name} ({r.duration_sec}s): {r.summary}")

    return "\n".join(lines)
