import json
import uuid

from app.config.settings import settings

from app.repositories.exploration_repository import (
    TERMINAL_STATES,
    get_exploration_revision,
    get_exploration_result,
    claim_exploration,
    release_exploration,
    complete_exploration,
)

from app.repositories.request_repository import (
    get_landing_page_request,
)

from app.repositories.s3_repository import (
    get_landing_page_html,
    upload_exploration_html,
)

from app.revision_patching.hybrid import execute_patch_only


EXPLORATION_LEASE_SECONDS = 330


def _handle_unclaimed_exploration(
    *,
    request_id: str,
    revision_id: str,
    source_revision_id: str,
) -> str:

    revision = get_exploration_revision(revision_id)

    if (
        revision is None
        or revision.get("request_id") != request_id
        or revision.get("source_revision_id") != source_revision_id
    ):
        raise ValueError("Invalid exploration revision")

    result = revision.get("exploration_result") or {}

    if result.get("status") in TERMINAL_STATES:
        return "already_terminal"

    raise RuntimeError("Exploration ownership unavailable")


def process_exploration(
    *,
    request_id: str,
    revision_id: str,
    source_revision_id: str,
    model_name: str | None,
    model_version: str | None,
    policy_version: str,
) -> str:

    attempt_id = uuid.uuid4().hex

    claimed = claim_exploration(
        request_id=request_id,
        revision_id=revision_id,
        source_revision_id=source_revision_id,
        attempt_id=attempt_id,
        lease_seconds=EXPLORATION_LEASE_SECONDS,
    )

    if not claimed:
        return _handle_unclaimed_exploration(
            request_id=request_id,
            revision_id=revision_id,
            source_revision_id=source_revision_id,
        )

    try:
        revision = get_exploration_revision(revision_id)

        if (
            revision is None
            or revision.get("request_id") != request_id
            or revision.get("source_revision_id") != source_revision_id
        ):
            raise ValueError("Invalid exploration revision")

        if not settings.REVISION_PATCH_ENABLED:

            reason = "patch_disabled"

            completed = complete_exploration(
                revision_id=revision_id,
                attempt_id=attempt_id,
                result={
                    "status": "FAILED",
                    "failure_reason": reason,
                },
            )

            if not completed:
                raise RuntimeError("Exploration ownership lost")

            return reason

        source_revision = get_exploration_revision(
            source_revision_id
        )

        if (
            source_revision is None
            or source_revision.get("request_id") != request_id
            or source_revision.get("status") != "COMPLETED"
        ):
            raise ValueError("Invalid source revision")

        source_bucket = source_revision.get("html_s3_bucket")
        source_key = source_revision.get("html_s3_key")

        if not source_bucket or not source_key:
            raise ValueError("Source HTML storage information missing")

        request_item = get_landing_page_request(request_id)

        if not request_item or not request_item.get("user_id"):
            raise ValueError("Landing page request not found")

        source_html = get_landing_page_html(
            bucket=source_bucket,
            key=source_key,
        )

        # PATCH만 실행하며 FULL fallback은 실행하지 않음
        generated, input_tokens, output_tokens = execute_patch_only(
            source_html=source_html,
            revision_prompt=revision["revision_prompt"],
        )

        # 브라우저 인프라 장애는 학습 라벨로 사용하지 않음
        if (
            not generated.patch_success
            and generated.failure_reason == "browser_execution_failed"
        ):
            raise RuntimeError("Exploration browser execution failed")

        result = {
            **generated.metadata,
            "status": "COMPLETED",
            "patch_success": generated.patch_success,
            "failure_reason": generated.failure_reason,
            "source_revision_id": source_revision_id,
            "model_name": model_name,
            "model_version": model_version,
            "policy_version": policy_version,
            "input_tokens": input_tokens,
            "output_tokens": output_tokens,
        }

        # PATCH가 성공했을 때만 결과 HTML 저장
        if generated.patch_success:

            if not generated.html:
                raise ValueError("Successful PATCH has no HTML")

            storage = upload_exploration_html(
                user_id=request_item["user_id"],
                request_id=request_id,
                revision_id=revision_id,
                attempt_id=attempt_id,
                html=generated.html,
            )

            result.update(storage)

        # DynamoDB에 결과 확정
        completed = complete_exploration(
            revision_id=revision_id,
            attempt_id=attempt_id,
            result=result,
        )

        if not completed:
            raise RuntimeError("Exploration ownership lost")

        print(
            json.dumps({
                "event": "exploration_completed",
                "request_id": request_id,
                "revision_id": revision_id,
                "attempt_id": attempt_id,
                "patch_success": generated.patch_success,
                "failure_reason": generated.failure_reason,
            }),
            flush=True,
        )

        return "completed"

    except Exception as exc:

        # DynamoDB 쓰기는 성공했지만 응답 수신에 실패했을 가능성까지 확인
        try:
            current = get_exploration_result(revision_id) or {}

            if current.get("status") in TERMINAL_STATES:
                return "already_terminal"

            if (
                current.get("status") == "PROCESSING"
                and current.get("attempt_id") == attempt_id
            ):
                release_exploration(
                    revision_id=revision_id,
                    attempt_id=attempt_id,
                    error_type=type(exc).__name__,
                )

        except Exception as recovery_error:
            print(
                json.dumps({
                    "event": "exploration_recovery_failed",
                    "revision_id": revision_id,
                    "attempt_id": attempt_id,
                    "error_type": type(recovery_error).__name__,
                }),
                flush=True,
            )

        print(
            json.dumps({
                "event": "exploration_failed",
                "request_id": request_id,
                "revision_id": revision_id,
                "attempt_id": attempt_id,
                "error_type": type(exc).__name__,
            }),
            flush=True,
        )

        # Lambda Handler까지 예외를 전달하여 SQS 재시도
        raise