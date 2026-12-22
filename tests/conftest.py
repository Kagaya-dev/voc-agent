"""让测试能 import 仓库根下的 `app` 包（它与 src/voc_agent 不同层）。"""

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
