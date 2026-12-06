from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import Any


@dataclass
class GateStageResult:
    stage_name: str
    passed: bool
    duration_sec: float
    summary: str
    metrics: dict[str, Any] = field(default_factory=dict)
    raw_outputs: list[str] = field(default_factory=list)


class EDAToolchainAdapter(ABC):
    """
    Vendor-agnostic interface for FPGA/SoC CI/CD pipelines.
    Implementations wrap vendor-specific Layer-1 tools (e.g., `modules/xilinx`, `modules/altera`, `modules/yosys`).
    """

    vendor_name: str = "abstract"

    @abstractmethod
    def run_stage1_lint_sim(self, work_dir: str, xdc_filename: str = "", run_sim: bool = True) -> GateStageResult:
        """Stage 1: Project discovery, IP revision lock check, and RTL simulation."""

    @abstractmethod
    def run_stage2_synth_structural(
        self, work_dir: str, top_module: str, part: str, xdc_filename: str = ""
    ) -> GateStageResult:
        """Stage 2: BD wrapper generation (if BD exists), synthesis, and post-synth DRC/Methodology."""

    @abstractmethod
    def run_stage3_pnr_signoff(self, work_dir: str, xdc_filename: str = "") -> GateStageResult:
        """Stage 3: Place & Route implementation + Timing, CDC, DRC, Methodology, and Power checks."""

    @abstractmethod
    def run_stage4_release_artifacts(
        self, work_dir: str, top_module: str, export_xsa: bool = False
    ) -> GateStageResult:
        """Stage 4: Hardware binary generation (.bit/.bin/.ltx/.xsa) and portable project script export."""
