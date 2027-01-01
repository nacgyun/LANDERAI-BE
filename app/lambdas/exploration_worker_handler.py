import json

from app.config.settings import settings

from app.messaging.exploration_events import (
    EXPLORATION_REQUESTED_EVENT,
    EXPLORATION_EVENT_VERSION,
)

from app.services.exploration_service import process_exploration

from app.repositories.exploration_repository import (
    reconcile_failed_exploration,
)


def _parse_message(record: dict) -> dict:

    message = json.loads(record.get("body") or "{}")

    if not isinstance(message, dict):
        raise ValueError("Invalid exploration message")

    if message.get("event_type") != EXPLORATION_REQUESTED_EVENT:
        raise ValueError("Unsupported exploration event type")

    version = message.get("event_version")

    if type(version) is not int or version != EXPLORATION_EVENT_VERSION:
        raise ValueError("Unsupported exploration event version")

    required_fields = (
        "request_id",
        "revision_id",
        "source_revision_id",
        "policy_version",
    )

    for field in required_fields:
        value = message.get(field)

        if not isinstance(value, str) or not value.strip():
            raise ValueError(f"Missing or invalid field: {field}")

    for field in ("model_name", "model_version"):
        value = message.get(field)

        if value is not None and not isinstance(value, str):
            raise ValueError(f"Invalid field: {field}")

    return message


def _process_exploration_record(record: dict) -> None:

    message = _parse_message(record)

    process_exploration(
        request_id=message["request_id"],
        revision_id=message["revision_id"],
        source_revision_id=message["source_revision_id"],
        model_name=message.get("model_name"),
        model_version=message.get("model_version"),
        policy_version=message["policy_version"],
    )


def _process_dlq_record(record: dict) -> None:

    try:
        message = _parse_message(record)

    except (ValueError, TypeError) as exc:
        print(
            json.dumps({
                "event": "exploration_invalid_dlq_message",
                "message_id": record.get("messageId"),
                "error_type": type(exc).__name__,
            }),
            flush=True,
        )

        # 잘못된 메시지는 데이터 변경 없이 종료
        return

    result = reconcile_failed_exploration(
        request_id=message["request_id"],
        revision_id=message["revision_id"],
        source_revision_id=message["source_revision_id"],
    )

    print(
        json.dumps({
            "event": "exploration_dlq_reconciliation",
            "request_id": message["request_id"],
            "revision_id": message["revision_id"],
            "result": result,
        }),
        flush=True,
    )

    if result in (
        "reconciled",
        "already_terminal",
        "invalid_revision",
    ):
        return

    # 다른 Worker가 실행 중이거나
    # 조건부 쓰기 도중 상태가 변경된 경우 재시도
    raise RuntimeError(
        f"Exploration reconciliation pending: {result}"
    )


def lambda_handler(event, context):

    records = event.get("Records", [])

    if not records:
        raise ValueError("SQS Records are required")

    if (
        not settings.EXPLORATION_QUEUE_ARN
        or not settings.EXPLORATION_DLQ_ARN
    ):
        raise ValueError("Exploration queue ARNs are required")

    for record in records:

        source_arn = record.get("eventSourceARN")

        if source_arn == settings.EXPLORATION_QUEUE_ARN:
            _process_exploration_record(record)

        elif source_arn == settings.EXPLORATION_DLQ_ARN:
            _process_dlq_record(record)

        else:
            raise ValueError("Unknown exploration event source")

    return {"processed": len(records)}