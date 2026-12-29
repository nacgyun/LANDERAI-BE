from functools import lru_cache
from time import monotonic

import boto3
from botocore.config import Config

from app.config.settings import settings


@lru_cache
def get_parameter_value(parameter_name: str, *, cache_window: int | None = None) -> str:
    client = boto3.client(
        "ssm",
        region_name=settings.AWS_DEFAULT_REGION or settings.REGION_NAME,
        config=Config(connect_timeout=1, read_timeout=1, retries={"total_max_attempts": 1})
        if cache_window is not None else None,
    )
    response = client.get_parameter(
        Name=parameter_name,
        WithDecryption=True,
    )
    return response["Parameter"]["Value"]


def get_patchpicker_credentials() -> tuple[str, str]:
    names = (settings.PATCHPICKER_CLIENT_ID_PARAMETER_NAME, settings.PATCHPICKER_CLIENT_SECRET_PARAMETER_NAME)
    if not all(names):
        raise ValueError("Missing PatchPicker parameter names")
    window = int(monotonic() // 240)
    return tuple(get_parameter_value(name, cache_window=window) for name in names)


def get_openai_api_key() -> str | None:
    if settings.OPENAI_API_KEY:
        return settings.OPENAI_API_KEY
    if settings.OPENAI_API_KEY_PARAMETER_NAME:
        return get_parameter_value(settings.OPENAI_API_KEY_PARAMETER_NAME)
    return None


def get_clerk_secret_key() -> str | None:
    if settings.CLERK_SECRET_KEY:
        return settings.CLERK_SECRET_KEY
    if settings.CLERK_SECRET_KEY_PARAMETER_NAME:
        return get_parameter_value(settings.CLERK_SECRET_KEY_PARAMETER_NAME)
    return None
