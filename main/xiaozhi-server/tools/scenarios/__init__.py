"""Scenario tests of the robot's behaviour. MIKROBI_SERVER names another checkout's main/xiaozhi-server to test instead of this one."""
import os
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = Path(os.environ.get("MIKROBI_SERVER") or HERE.parents[1]).resolve()
sys.path.insert(0, str(ROOT))  # Checks and prepared content come from the server under test, too.
