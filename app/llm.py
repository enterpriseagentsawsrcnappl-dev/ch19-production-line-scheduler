"""Scheduler reasoning adapter. Slot choice is deterministic and never delegated to a model.

OfflineModel writes the conflict summary from the facts. BedrockModel writes the same summary with a Bedrock
model when SCHED_MODEL_PROVIDER=bedrock. It needs AWS credentials and is not used in tests.
"""

from __future__ import annotations

from typing import Protocol

from app.config import Settings


class SchedulerModel(Protocol):
    name: str

    def summarise_conflict(self, job_id: str, machine_type: str, attempts: int) -> str: ...


class OfflineModel:
    name = "offline-template-v1"

    def summarise_conflict(self, job_id: str, machine_type: str, attempts: int) -> str:
        return (f"Job {job_id} needs a {machine_type} slot run. {attempts} proposals failed to claim free capacity; "
                "the plant manager must choose a window or a line.")


class BedrockModel:
    """Writes the conflict summary with a Bedrock model. Needs AWS credentials; not used in tests."""

    name = "bedrock"

    def __init__(self, settings: Settings) -> None:
        import boto3

        self._client = boto3.client("bedrock-runtime", region_name=settings.aws_region)
        self._model_id = settings.bedrock_model_id

    def summarise_conflict(self, job_id: str, machine_type: str, attempts: int) -> str:
        resp = self._client.converse(
            modelId=self._model_id,
            messages=[{"role": "user", "content": [{"text":
                f"In two sentences, summarise a scheduling conflict: job {job_id} needs a {machine_type} machine; "
                f"{attempts} proposals failed to claim capacity. Do not invent slot numbers."}]}],
            inferenceConfig={"maxTokens": 120, "temperature": 0},
        )
        return resp["output"]["message"]["content"][0]["text"].strip()


def build_model(settings: Settings) -> SchedulerModel:
    if settings.model_provider == "bedrock":
        return BedrockModel(settings)
    return OfflineModel()
