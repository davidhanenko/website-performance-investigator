import json
from datetime import datetime
from pathlib import Path


def create_run_dir(run_name: str) -> Path:
    timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    dir_path = Path(f"runs/{timestamp}_{run_name}")
    dir_path.mkdir(parents=True, exist_ok=True)
    return dir_path


def create_run_file(run_dir: Path, file_name: str, data: dict) -> Path:
    path = run_dir / file_name
    path.write_text(json.dumps(data, indent=2))
    return path
