import base64
import mimetypes
from pathlib import Path

from langchain.chat_models import init_chat_model

from wpi.config import settings


def get_model(model: str | None = None, effort: str | None = None):
    # langchain sets no timeout by default: a call whose answer never comes would wait forever
    return init_chat_model(model=model or settings.model, effort=effort or settings.effort,
                           timeout=settings.model_timeout_s)


def image_block(path: Path) -> dict:
    # Anthropic takes the media type from mime_type: page screenshots are PNG, trace frames JPEG
    return {"type": "image", "base64": base64.b64encode(path.read_bytes()).decode(),
            "mime_type": mimetypes.guess_file_type(path)[0]}
