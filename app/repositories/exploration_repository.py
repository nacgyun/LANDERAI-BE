import time

from datetime import datetime, timedelta, timezone
from decimal import Decimal
from typing import Any

from boto3.dynamodb.conditions import Attr
from botocore.exceptions import ClientError

from app.repositories.dynamodb_setup import (
    get_result_table
)


TERMINAL_STATES = {
    "COMPLETED",
    "FAILED"
}


def _now() -> str:

    return datetime.now(
        timezone.utc
    ).isoformat()


def _to_dynamodb_safe_value(value: Any) -> Any:

    if isinstance(value, float):
        return Decimal(str(value))

    if isinstance(value, dict):
        return {
            key: _to_dynamodb_safe_value(child)
            for key, child in value.items()
        }

    if isinstance(value, list):
        return [
            _to_dynamodb_safe_value(child)
            for child in value
        ]

    return value


def _is_conditional_failure(exc: ClientError) -> bool:

    return (
        exc.response["Error"]["Code"]
        == "ConditionalCheckFailedException"
    )


def get_exploration_result(
    revision_id: str
) -> dict | None:

    response = get_result_table().get_item(
        Key={
            "result_id": revision_id
        },
        ConsistentRead=True
    )

    item = response.get("Item")

    if item is None:
        return None

    return item.get("exploration_result")

def get_exploration_revision(revision_id: str) -> dict | None:

    response = get_result_table().get_item(
        Key={"result_id": revision_id},
        ConsistentRead=True,
    )

    item = response.get("Item")

    if not item or item.get("item_type") != "REVISION":
        return None

    return item

def reconcile_failed_exploration(
    *,
    request_id: str,
    revision_id: str,
    source_revision_id: str,
    failure_reason: str = "sqs_retry_exhausted",
) -> str:

    table = get_result_table()
    failed_result = {
        "status": "FAILED",
        "failure_reason": failure_reason,
        "completed_at": _now(),
    }
    response = table.get_item(
        Key={"result_id": revision_id},
        ConsistentRead=True,
    )

    item = response.get("Item")

    # 존재하지 않거나 잘못된 Revision인지 확인
    if (
        not item
        or item.get("item_type") != "REVISION"
        or item.get("request_id") != request_id
        or item.get("source_revision_id") != source_revision_id
    ):
        return "invalid_revision"

    current = item.get("exploration_result")
    now_epoch = int(time.time())

    condition = (
        Attr("item_type").eq("REVISION")
        & Attr("request_id").eq(request_id)
        & Attr("source_revision_id").eq(source_revision_id)
    )

    if current is None:
        condition &= Attr("exploration_result").not_exists()

    else:
        status = current.get("status")
        attempt_id = current.get("attempt_id")

        # 이미 최종 결과가 저장된 경우
        if status in TERMINAL_STATES:
            return "already_terminal"

        # PROCESSING 상태인 경우 Lease 확인
        if status == "PROCESSING":
            lease_until = current.get("lease_until")

            if lease_until is None:
                raise ValueError("Missing exploration lease")

            if lease_until > now_epoch:
                return "active_owner"

            condition &= (
                Attr("exploration_result.status").eq("PROCESSING")
                & Attr("exploration_result.lease_until").lte(now_epoch)
            )

        elif status == "RETRYABLE":
            condition &= Attr(
                "exploration_result.status"
            ).eq("RETRYABLE")

        else:
            raise ValueError(
                f"Unexpected exploration status: {status}"
            )

        if not attempt_id:
            raise ValueError("Missing exploration attempt_id")

        # 조회 이후 다른 Worker가 소유권을 가져갔는지 확인
        condition &= Attr(
            "exploration_result.attempt_id"
        ).eq(attempt_id)

    failed_result = {
        "status": "FAILED",
        "failure_reason": "sqs_retry_exhausted",
        "completed_at": _now(),
    }

    if current is not None:
        failed_result["attempt_id"] = current["attempt_id"]

    try:
        table.update_item(
            Key={"result_id": revision_id},
            UpdateExpression="SET exploration_result = :result",
            ConditionExpression=condition,
            ExpressionAttributeValues={
                ":result": failed_result,
            },
        )

        return "reconciled"

    except ClientError as exc:
        if _is_conditional_failure(exc):
            return "state_changed"

        raise

def claim_exploration(
    *,
    request_id: str,
    revision_id: str,
    source_revision_id: str,
    attempt_id: str,
    lease_seconds: int
) -> bool:

    if lease_seconds <= 0:
        raise ValueError(
            "Lease seconds must be positive"
        )

    now_epoch = int(time.time())

    ownership = {
        "status": "PROCESSING",
        "attempt_id": attempt_id,
        "lease_until": now_epoch + lease_seconds,
        "started_at": _now()
    }

    eligible_state = (
        Attr("exploration_result").not_exists()

        | Attr("exploration_result.status").eq(
            "RETRYABLE"
        )

        | (
            Attr("exploration_result.status").eq(
                "PROCESSING"
            )
            & Attr("exploration_result.lease_until").lte(
                now_epoch
            )
        )
    )

    try:

        get_result_table().update_item(
            Key={
                "result_id": revision_id
            },

            UpdateExpression=(
                "SET exploration_result = :result"
            ),

            ConditionExpression=(
                Attr("item_type").eq("REVISION")
                & Attr("request_id").eq(request_id)
                & Attr("source_revision_id").eq(
                    source_revision_id
                )
                & Attr("status").is_in([
                    "PROCESSING",
                    "COMPLETED",
                    "FAILED",
                ])
                & eligible_state
            ),

            ExpressionAttributeValues={
                ":result": ownership
            }
        )

        return True

    except ClientError as exc:

        if _is_conditional_failure(exc):
            return False

        raise


def release_exploration(
    *,
    revision_id: str,
    attempt_id: str,
    error_type: str
) -> bool:

    result = {
        "status": "RETRYABLE",
        "attempt_id": attempt_id,
        "error_type": error_type,
        "failed_at": _now()
    }

    try:

        get_result_table().update_item(
            Key={
                "result_id": revision_id
            },

            UpdateExpression=(
                "SET exploration_result = :result"
            ),

            ConditionExpression=(
                Attr("exploration_result.status").eq(
                    "PROCESSING"
                )
                & Attr("exploration_result.attempt_id").eq(
                    attempt_id
                )
            ),

            ExpressionAttributeValues={
                ":result": result
            }
        )

        return True

    except ClientError as exc:

        if _is_conditional_failure(exc):
            return False

        raise


def complete_exploration(
    *,
    revision_id: str,
    attempt_id: str,
    result: dict[str, Any]
) -> bool:

    if result.get("status") not in TERMINAL_STATES:
        raise ValueError(
            "Invalid terminal exploration status"
        )

    table = get_result_table()

    terminal_result = _to_dynamodb_safe_value({
        **result,
        "attempt_id": attempt_id,
        "completed_at": _now()
    })

    for _ in range(5):

        response = table.get_item(
            Key={
                "result_id": revision_id
            },
            ConsistentRead=True
        )

        item = response.get("Item")

        if item is None:
            raise ValueError(
                "Revision not found"
            )

        current = item.get("exploration_result") or {}

        if (
            current.get("status") != "PROCESSING"
            or current.get("attempt_id") != attempt_id
        ):
            return False

        revision_status = item["status"]

        condition = (
            Attr("status").eq(revision_status)
            & Attr("exploration_result.status").eq(
                "PROCESSING"
            )
            & Attr("exploration_result.attempt_id").eq(
                attempt_id
            )
        )

        update_expression = (
            "SET exploration_result = :result"
        )

        values = {
            ":result": terminal_result
        }

        if revision_status in ("COMPLETED", "FAILED"):

            previous_updated_at = item["updated_at"]

            previous_time = datetime.fromisoformat(
                previous_updated_at
            )

            next_time = max(
                datetime.now(timezone.utc),
                previous_time + timedelta(microseconds=1)
            )

            update_expression += (
                ", updated_at = :updated_at"
            )

            values[":updated_at"] = next_time.isoformat()

            condition = (
                condition
                & Attr("updated_at").eq(
                    previous_updated_at
                )
            )

        try:

            table.update_item(
                Key={
                    "result_id": revision_id
                },

                UpdateExpression=update_expression,

                ConditionExpression=condition,

                ExpressionAttributeValues=values
            )

            return True

        except ClientError as exc:

            if not _is_conditional_failure(exc):
                raise

    raise RuntimeError(
        "Exploration completion conflict"
    )