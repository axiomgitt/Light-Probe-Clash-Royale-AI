"""How many processor threads a model may use. Measured on a 6-core laptop with the game running:
4 give the lowest thinking time for every model, 6 are not faster, and 1 or 2 are slower."""
import os

os.environ.setdefault("KMP_BLOCKTIME", "0")   # read as PyTorch loads: its threads sleep between two decisions instead of spinning


def count(wanted: int = 4) -> int:
    return max(1, min(wanted, (os.cpu_count() or 2) // 2))


def pytorch() -> None:
    import torch
    torch.set_num_threads(count())
