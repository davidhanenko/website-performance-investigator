from langchain.chat_models import init_chat_model

from wpi.config import settings


def get_model(model: str | None = None, effort: str | None = None):
    return init_chat_model(model=model or settings.model, effort=effort or settings.effort)
