import base64
from pathlib import Path

from langchain.chat_models import init_chat_model

from wpi.config import settings


def get_model(model: str | None = None, effort: str | None = None):
    return init_chat_model(model=model or settings.model, effort=effort or settings.effort)


def image_block(path: Path) -> dict:
    return {"type": "image", "base64": base64.b64encode(path.read_bytes()).decode(),
            "mime_type": "image/png"}
