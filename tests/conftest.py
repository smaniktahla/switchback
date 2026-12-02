import os
from pathlib import Path


os.environ.setdefault(
    "SWITCHBACK_CANDIDATES",
    str(Path(__file__).resolve().parent / "fixtures" / "candidates.json"),
)
