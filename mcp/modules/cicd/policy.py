from dataclasses import asdict, dataclass, field
import json
from pathlib import Path
from typing import Any


@dataclass
class CIGatePolicy:
    """Declarative CI/CD sign-off thresholds independent of any EDA vendor."""
    min_wns_ns: float = 0.0
    min_whs_ns: float = 0.0
    max_unconstrained_ios: int = 0
    max_drc_violation_groups: int = 0
    max_methodology_violation_groups: int = 0
    max_cdc_violation_groups: int = 0
    max_junction_temp_c: float = 85.0
    max_total_power_w: float = 10.0
    fail_on_locked_ip: bool = True
    allowed_drc_ids: list[str] = field(default_factory=list)
    allowed_methodology_ids: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_file_or_defaults(cls, project_dir: Path, policy_file: str = "ci_policy.json") -> "CIGatePolicy":
        p = project_dir / policy_file
        if not p.is_file():
            return cls()
        data = json.loads(p.read_text(encoding="utf-8"))
        valid_keys = cls.__dataclass_fields__.keys()
        filtered = {k: v for k, v in data.items() if k in valid_keys}
        return cls(**filtered)
