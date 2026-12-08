from langchain.chat_models import init_chat_model

from wpi.config import settings


def get_model():
    return init_chat_model(
        model=settings.model, effort=settings.effort
    )
