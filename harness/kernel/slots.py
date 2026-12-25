"""Multi-instance GPU/NPU slot slicing with per-device fcntl locks and exclusive mode."""
from __future__ import annotations

from contextlib import contextmanager
from dataclasses import asdict, dataclass
import fcntl, json, os, time
from pathlib import Path
from typing import Iterator
from .config import KernelConfig

class SlotBusyError(RuntimeError):
    pass

@dataclass(frozen=True)
class GPUSlot:
    slot_id: int; gpus: tuple[int, ...]; port: int; numa_hint: int; cache_dir: str

    def env_overrides(self) -> dict[str, str]:
        vis, base = ",".join(map(str, self.gpus)), Path(self.cache_dir)
        for sub in ("triton", "inductor", "tmp"): (base / sub).mkdir(parents=True, exist_ok=True)
        return {"CUDA_VISIBLE_DEVICES": vis, "ASCEND_RT_VISIBLE_DEVICES": vis, "HARNESS_VISIBLE_DEVICES": vis,
                "HARNESS_TP_SIZE": str(len(self.gpus)), "HARNESS_SLOT_ID": str(self.slot_id),
                "HARNESS_PORT": str(self.port), "HARNESS_NUMA_HINT": str(self.numa_hint),
                "TRITON_CACHE_DIR": str(base / "triton"), "TORCHINDUCTOR_CACHE_DIR": str(base / "inductor"),
                "TMPDIR": str(base / "tmp")}

    def to_dict(self) -> dict: return {**asdict(self), "gpus": list(self.gpus)}

def compute_slots(cfg: KernelConfig, tp_size: int | None = None) -> list[GPUSlot]:
    total, tp = int(cfg.resources["total_gpus"]), int(tp_size or cfg.resources["default_tp"])
    if tp <= 0 or tp > total: raise ValueError(f"Invalid tp_size={tp} for total_gpus={total}")
    half, cache_root = max(1, total // 2), cfg.root / cfg.resources["cache_root"]
    return [GPUSlot(i, tuple(range(i * tp, (i + 1) * tp)),
                    int(cfg.resources["base_port"]) + i * tp * int(cfg.resources["port_stride"]),
                    0 if i * tp < half else 1, str((cache_root / f"tp{tp}_slot{i}").resolve()))
            for i in range(total // tp)]

class SlotManager:
    def __init__(self, cfg: KernelConfig) -> None:
        self.cfg, self.lock_dir = cfg, cfg.root / cfg.resources["lock_dir"]
        self.lock_dir.mkdir(parents=True, exist_ok=True)

    def _try_lock(self, gpus: tuple[int, ...], owner: str) -> list[object] | None:
        handles: list[object] = []
        for g in sorted(gpus):
            fh = (self.lock_dir / f"gpu_{g}.lock").open("a+")
            try: fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError: fh.close(); self._release(handles); return None
            fh.seek(0); fh.truncate()
            fh.write(json.dumps({"gpu": g, "pid": os.getpid(), "owner": owner, "ts": time.time()}) + "\n")
            fh.flush(); handles.append(fh)
        return handles

    @staticmethod
    def _release(handles: list[object]) -> None:
        for fh in handles:
            try: fcntl.flock(fh.fileno(), fcntl.LOCK_UN)
            finally: fh.close()

    def is_busy(self, gpu_id: int) -> bool:
        p = self.lock_dir / f"gpu_{gpu_id}.lock"
        if not p.exists(): return False
        with p.open("a+") as fh:
            try: fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError: return True
            fcntl.flock(fh.fileno(), fcntl.LOCK_UN); return False

    def list_status(self, tp_size: int | None = None) -> list[dict]:
        return [{**s.to_dict(), "busy": bool(b := [g for g in s.gpus if self.is_busy(g)]), "busy_gpus": b}
                for s in compute_slots(self.cfg, tp_size)]

    @contextmanager
    def lease(self, tp_size: int | None = None, slot_id: int | None = None,
              exclusive: bool = False, owner: str = "eval", wait_sec: float = 0.0) -> Iterator[GPUSlot]:
        slots, all_gpus = compute_slots(self.cfg, tp_size), tuple(range(int(self.cfg.resources["total_gpus"])))
        deadline = time.time() + max(0.0, float(wait_sec))
        while True:
            targets = [(slots[slot_id or 0], all_gpus, f"{owner}:excl")] if exclusive else [
                (s, s.gpus, f"{owner}:s{s.slot_id}") for s in ([slots[slot_id]] if slot_id is not None else slots)]
            for slot, gpus, tag in targets:
                if (handles := self._try_lock(gpus, tag)) is not None:
                    try: yield slot
                    finally: self._release(handles)
                    return
            if time.time() >= deadline:
                raise SlotBusyError("Exclusive node busy" if exclusive else f"No free slot (tp={tp_size}, slot={slot_id})")
            time.sleep(0.05)
