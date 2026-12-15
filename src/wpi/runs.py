import json
from datetime import datetime
from pathlib import Path

from pydantic import BaseModel, ValidationError


def save_json(run_dir: Path, name: str, model: BaseModel) -> Path:
    path = run_dir / name
    path.write_text(model.model_dump_json(indent=2))
    return path


def append_jsonl(run_dir: Path, name: str, model: BaseModel) -> Path:
    path = run_dir / name
    # one record per line: a run that crashes keeps every line written before it
    with path.open("a") as f:
        f.write(model.model_dump_json() + "\n")
    return path


def create_run_dir(run_name: str) -> Path:
    timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    dir_path = Path(f"runs/{timestamp}_{run_name}")
    dir_path.mkdir(parents=True, exist_ok=True)
    return dir_path


def create_run_file(run_dir: Path, file_name: str, data: dict) -> Path:
    path = run_dir / file_name
    path.write_text(json.dumps(data, indent=2))
    return path


def read_jsonl[M: BaseModel](run_dir: Path, name: str, model: type[M]) -> list[M]:
    path = run_dir / name
    if not path.exists():
        return []
    lines = path.read_text().splitlines()
    records = []
    for n, line in enumerate(lines, 1):
        try:
            records.append(model.model_validate_json(line))
        except ValidationError:
            # a crash mid-write can cut only the last line; a bad line elsewhere is a real error
            if n < len(lines):
                raise
    return records
