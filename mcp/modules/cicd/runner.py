from pathlib import Path
from typing import Any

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
