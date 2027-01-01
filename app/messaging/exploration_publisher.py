import json

import boto3

from botocore.config import Config

from app.config.settings import settings
from app.messaging.exploration_events import (
    EXPLORATION_REQUESTED_EVENT,
    EXPLORATION_EVENT_VERSION
)


def _get_sqs_client():

    client_kwargs = {
        "region_name": (
            settings.AWS_DEFAULT_REGION
            or settings.REGION_NAME
        ),
        "config": Config(
            connect_timeout=1,
            read_timeout=2,
            retries={
                "total_max_attempts": 1
            }
        )
    }

    if settings.SQS_ENDPOINT_URL:
        client_kwargs.update({
            "endpoint_url": settings.SQS_ENDPOINT_URL,
            "aws_access_key_id": "dummy",
            "aws_secret_access_key": "dummy",
            "aws_session_token": None,
        })

    return boto3.client(
        "sqs",
        **client_kwargs
    )


def publish_exploration_requested(
    *,
    request_id: str,
    revision_id: str,
    source_revision_id: str,
    model_name: str | None,
    model_version: str | None,
    policy_version: str
) -> str:

    if not settings.EXPLORATION_QUEUE_URL:
        raise ValueError(
            "EXPLORATION_QUEUE_URL is required"
        )

    response = _get_sqs_client().send_message(
        QueueUrl=settings.EXPLORATION_QUEUE_URL,

        MessageBody=json.dumps({
            "event_type": EXPLORATION_REQUESTED_EVENT,
            "event_version": EXPLORATION_EVENT_VERSION,
            "request_id": request_id,
            "revision_id": revision_id,
            "source_revision_id": source_revision_id,
            "model_name": model_name,
            "model_version": model_version,
            "policy_version": policy_version
        }),

        MessageAttributes={
            "event_type": {
                "DataType": "String",
                "StringValue": EXPLORATION_REQUESTED_EVENT
            }
        }
    )

    return response["MessageId"]