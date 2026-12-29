import asyncio
import json
from dataclasses import dataclass
from time import perf_counter

import httpx

from app.config.settings import settings

LABEL_MAP = {1: "PATCH", 0: "FULL"}
FEATURES = {
    "html_size_bytes": "html_size_bytes",
    "element_count": "element_count",
    "dom_max_depth": "dom_max_depth",
    "section_count": "section_count",
    "script_size_bytes": "script_size_bytes",
    "event_listener_count": "event_listener_count",
    "css_rule_count": "css_rule_count",
    "css_variable_count": "css_variable_count",
    "keyframe_count": "keyframe_count",
    "media_query_count": "media_query_count",
}


@dataclass(frozen=True)
class Prediction:
    route: str
    model_name: str
    model_version: str | None
    latency_ms: int


class InferenceError(Exception):
    latency_ms = None


def build_inputs(prompt, features):
    values = {"request": prompt, "category": features["category"]}
    if any(not isinstance(v, str) or not v.strip() for v in values.values()):
        raise ValueError("invalid text")
    for name, key in FEATURES.items():
        value = features[key]
        if type(value) is not int or not 0 <= value < 2**63:
            raise ValueError("invalid feature")
        values[name] = value
    return [
        {"name": name, "datatype": "BYTES" if isinstance(value, str) else "INT64",
         "shape": [1, 1], "data": [value]}
        for name, value in values.items()
    ]


async def _post(inputs, credentials):
    url = httpx.URL(settings.PATCHPICKER_URL)
    if url.scheme != "https" or not url.host or url.userinfo:
        raise InferenceError("invalid_url")
    timeout = httpx.Timeout(settings.PATCHPICKER_READ_TIMEOUT, connect=settings.PATCHPICKER_CONNECT_TIMEOUT)
    headers = {"CF-Access-Client-Id": credentials[0], "CF-Access-Client-Secret": credentials[1]}
    async with httpx.AsyncClient(timeout=timeout, follow_redirects=False) as client:
        async with client.stream("POST", url, headers=headers, json={"inputs": inputs}) as response:
            if response.status_code != 200:
                raise InferenceError(f"http_{response.status_code}")
            body = bytearray()
            async for chunk in response.aiter_bytes():
                body.extend(chunk)
                if len(body) > 65536:
                    raise InferenceError("invalid_response")
            return json.loads(body)


def predict(inputs, credentials):
    started = perf_counter()
    try:
        result = asyncio.run(asyncio.wait_for(_post(inputs, credentials), timeout=4))
        output, = result["outputs"]
        data = output["data"]
        if (output["datatype"] != "INT64" or output["shape"] != [1, 1]
                or not isinstance(data, list) or len(data) != 1
                or type(data[0]) is not int or data[0] not in LABEL_MAP
                or result["model_name"] != "tfidf-lr"
                or not isinstance(result.get("model_version", ""), str)):
            raise InferenceError("invalid_response")
        return Prediction(LABEL_MAP[data[0]], result["model_name"], result.get("model_version"),
                          round((perf_counter() - started) * 1000))
    except InferenceError as exc:
        error = exc
    except (httpx.TimeoutException, TimeoutError):
        error = InferenceError("timeout")
    except httpx.RequestError:
        error = InferenceError("connection_error")
    except (KeyError, ValueError, TypeError, AttributeError):
        error = InferenceError("invalid_response")
    error.latency_ms = round((perf_counter() - started) * 1000)
    raise error
