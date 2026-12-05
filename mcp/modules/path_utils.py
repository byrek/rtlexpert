import re
from pathlib import Path


def resolve_llm_path(raw_path: str) -> Path:
    """
    Resolves user/LLM path strings and repairs common local-LLM BPE tokenizer
    space-insertion artifacts (e.g., '.../s sandbox/...' -> '.../sandbox/...').
    """
    cleaned = raw_path.strip()
    p = Path(cleaned)
    if p.exists():
        return p.resolve()

    fixed = re.sub(r"/([a-zA-Z])\s+\1([a-zA-Z0-9_.-]+)", r"/\1\2", cleaned)
    p_fixed = Path(fixed)
    if p_fixed.exists():
        return p_fixed.resolve()

    return p.resolve()


def rel_path(path: Path, base: Path | None = None) -> str:
    """
    Returns a clean POSIX relative path for LLM/DPO trajectory cleanliness,
    preventing machine-specific absolute home paths from leaking into tool outputs.
    """
    try:
        root = base.resolve() if base else Path.cwd().resolve()
        rel = path.resolve().relative_to(root).as_posix()
        return rel if rel else "."
    except ValueError:
        return path.name


def sanitize_project_prefix(text: str, project_dir: Path) -> str:
    """Strips absolute project directory prefixes from tool logs and diagnostics."""
    prefix = str(project_dir.resolve()) + "/"
    return text.replace(prefix, "")
