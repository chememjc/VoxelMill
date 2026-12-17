"""Version 1 core contracts. Distances are mm; matrices map column vectors."""
from __future__ import annotations
from dataclasses import dataclass, field, asdict
from pathlib import Path
from typing import Any, Callable, Iterator, Protocol
import threading
import numpy as np

SCHEMA_VERSION = 1

class VoxelMillError(Exception):
    def __init__(self, code: str, message: str, details: dict | None = None):
        super().__init__(message)
        self.code, self.details = code, details or {}
    def to_dict(self):
        return {"code": self.code, "message": str(self), "details": self.details}

class Canceled(VoxelMillError):
    def __init__(self):
        super().__init__("canceled", "Operation canceled")

class CancellationToken:
    def __init__(self):
        self._event = threading.Event()
    def cancel(self):
        self._event.set()
    def check(self):
        if self._event.is_set():
            raise Canceled()

Progress = Callable[[str, int, int], None]

def no_progress(stage: str, completed: int, total: int) -> None:
    pass

@dataclass
class ResourceBudget:
    memory_gib: float = 32.0
    # 0 derives one worker per physical core, the same "0 means derive"
    # convention the support geometry settings use. Resolved in __post_init__
    # so every consumer downstream sees a real count.
    workers: int = 0
    scratch_dir: str | None = None
    acceleration: str = 'auto'
    cuda_device: int = 0
    # Which class of core to prefer when pinning. 'performance' for foreground
    # work, 'efficiency' for background jobs that must not stall an editor,
    # 'all' to decline to restrict the process at all.
    worker_policy: str = 'performance'
    # Carried on the resources table so settings can splat into this dataclass.
    # It is not a memory limit; hooks.py reads settings, not the budget.
    post_slice_hook: str | None = None
    def __post_init__(self):
        if not np.isfinite(self.memory_gib) or self.memory_gib < 0.25 or not 0 <= self.workers <= 32:
            raise VoxelMillError("resource_budget", "Memory must be >= 0.25 GiB and workers between 0 and 32, 0 to derive")
        if self.workers == 0:
            from .topology import default_workers
            self.workers = default_workers()
        if self.acceleration not in ('auto', 'cpu', 'cuda') or self.cuda_device < 0:
            raise VoxelMillError("resource_budget", "Acceleration must be auto, cpu, or cuda and CUDA device nonnegative")
        if self.worker_policy not in ('performance', 'efficiency', 'all'):
            raise VoxelMillError("resource_budget", "Worker policy must be performance, efficiency, or all")
        if self.scratch_dir is not None:
            # Every command spills through tempfile under this directory, which
            # needs it to exist; a new --scratch-dir is created, not refused.
            from .resources import scratch_parent
            self.scratch_dir = scratch_parent(self.scratch_dir)
    def require(self, estimated_bytes: int, operation: str):
        from .memory import check
        check(estimated_bytes, operation, self.memory_gib)
    def reserve(self, estimated_bytes: int, operation: str):
        """Check, then hold the bytes in the process ledger until the block exits."""
        from contextlib import contextmanager
        from .memory import check, ledger
        @contextmanager
        def held():
            check(estimated_bytes, operation, self.memory_gib)
            with ledger().reserve(estimated_bytes, operation):
                yield
        return held()

@dataclass
class MeshAsset:
    path: Path
    sha256: str
    triangle_count: int
    bounds: list[list[float]]
    units: str = "mm"
    source_format: str = "binary_stl"

@dataclass
class Placement:
    matrix: list[list[float]]
    rotation_deg: list[float]
    center_offset_mm: list[float]
    model_lift_mm: float
    bounds: list[list[float]]
    search: dict[str, Any] = field(default_factory=dict)
    # Per-axis scale factors and mirrored axes. Defaults keep every existing
    # project and every caller that predates them resolving unchanged.
    scale: list[float] = field(default_factory=lambda: [1.0, 1.0, 1.0])
    mirror: list[bool] = field(default_factory=lambda: [False, False, False])

@dataclass
class SupportNode:
    id: str
    position_mm: list[float]
    kind: str  # foot, junction, contact
    # Set by support_export.assign_trees; -1 means "not assigned".
    tree_id: int = -1
    # Free-form extra facts (routing level, anchor reason). None when unset.
    details: dict[str, Any] | None = None

@dataclass
class SupportEdge:
    start: str
    end: str
    radius_mm: float
    kind: str = "pillar"
    tree_id: int = -1
    details: dict[str, Any] | None = None

@dataclass
class SupportGraph:
    nodes: list[SupportNode] = field(default_factory=list)
    edges: list[SupportEdge] = field(default_factory=list)
    overrides: list[dict[str, Any]] = field(default_factory=list)
    diagnostics: list[dict[str, Any]] = field(default_factory=list)

def graph_dict(graph):
    """``asdict`` for a SupportGraph that omits unset tree ids and details.

    Reports and projects written before trees existed keep their exact shape;
    the keys appear only once something sets them.
    """
    from dataclasses import asdict
    out = asdict(graph)
    for part in ("nodes", "edges"):
        for item in out[part]:
            if item.get("tree_id", -1) == -1:
                item.pop("tree_id", None)
            if item.get("details") is None:
                item.pop("details", None)
    return out

@dataclass
class Diagnostic:
    code: str
    message: str
    severity: str = "error"
    layer: int | None = None
    position_mm: list[float] | None = None
    details: dict[str, Any] = field(default_factory=dict)

@dataclass
class ValidationReport:
    diagnostics: list[Diagnostic] = field(default_factory=list)
    checks: dict[str, str] = field(default_factory=dict)  # pass, fail, not_run
    metrics: dict[str, Any] = field(default_factory=dict)
    schema_version: int = SCHEMA_VERSION
    @property
    def passed(self) -> bool:
        """Pass needs every check run and none failed.

        ``warn`` is an acceptable outcome; ``not_run`` is not, because a check
        that did not run cannot be reported as satisfied.
        """
        return (bool(self.checks) and all(v in ("pass", "warn") for v in self.checks.values())
                and not any(d.severity == "error" for d in self.diagnostics))
    def to_dict(self):
        return {**asdict(self), "passed": self.passed}
    def fail(self, code: str, message: str, **kwargs):
        self.diagnostics.append(Diagnostic(code, message, **kwargs))
        self.checks[code] = "fail"

@dataclass
class Layer:
    index: int
    z_mm: float
    mask: np.ndarray  # uint8 occupancy [y,x]; origin lower-left, x right, y up

class LayerStream(Protocol):
    def __iter__(self) -> Iterator[Layer]: ...

class PrinterAdapter(Protocol):
    def discover(self) -> list[dict[str, Any]]: ...
    def connect(self, address: str) -> dict[str, Any]: ...
    def status(self) -> dict[str, Any]: ...
    def upload(self, path: Path, cancel: CancellationToken, progress: Progress) -> str: ...
    def start(self, remote_id: str) -> None: ...
    def pause(self) -> None: ...
    def resume(self) -> None: ...
    def cancel(self) -> None: ...
    def camera(self) -> str | None: ...
