"""Tests run against the frozen FICTIONAL catalog in tests/fixtures, so they stay stable when the demo catalog changes."""
import os
from pathlib import Path

os.environ["VERIPAY_FIXTURES"] = str(Path(__file__).resolve().parent / "fixtures")
