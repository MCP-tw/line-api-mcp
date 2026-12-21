import json
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

if Path.home() == Path(os.path.expanduser("~root")) or (Path.home() / ".line-client").exists():
    sys.exit("run with an isolated HOME")


def write(name: str, data) -> None:
    out = Path(sys.argv[1]) / name
    out.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(out)
