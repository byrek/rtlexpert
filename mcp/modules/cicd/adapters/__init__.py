from .base import EDAToolchainAdapter, GateStageResult
from .xilinx_adapter import XilinxToolchainAdapter

ADAPTER_REGISTRY: dict[str, type[EDAToolchainAdapter]] = {
    "xilinx": XilinxToolchainAdapter,
}


def get_toolchain_adapter(vendor: str) -> EDAToolchainAdapter:
    key = vendor.strip().lower()
    if key not in ADAPTER_REGISTRY:
        supported = ", ".join(sorted(ADAPTER_REGISTRY.keys()))
        raise ValueError(f"Unsupported EDA vendor '{vendor}'. Available adapters: {supported}")
    return ADAPTER_REGISTRY[key]()
