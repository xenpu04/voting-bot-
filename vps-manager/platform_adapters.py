"""Fail-closed provider interfaces for ZEVIX.

No provider is implicitly selected. Real compute, build, object-storage and
merchant adapters must be implemented, reviewed and configured separately.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Protocol


@dataclass(frozen=True)
class AdapterStatus:
    name: str
    configured: bool
    enabled: bool
    reason: str


class ComputeProvider(Protocol):
    def status(self) -> AdapterStatus: ...
    def create_instance(self, request: dict[str, Any]) -> dict[str, Any]: ...
    def delete_instance(self, provider_id: str) -> dict[str, Any]: ...


class BuildRunner(Protocol):
    def status(self) -> AdapterStatus: ...
    def submit_build(self, request: dict[str, Any]) -> dict[str, Any]: ...


class ObjectStorage(Protocol):
    def status(self) -> AdapterStatus: ...
    def put_encrypted_backup(self, name: str, content: bytes) -> dict[str, Any]: ...


class PaymentVerifier(Protocol):
    def status(self) -> AdapterStatus: ...
    def verify(self, reference: str, amount_minor: int, currency: str) -> dict[str, Any]: ...


class DisabledComputeProvider:
    def status(self) -> AdapterStatus:
        return AdapterStatus("compute", False, False, "No authorized cloud provider is configured.")

    def create_instance(self, request: dict[str, Any]) -> dict[str, Any]:
        return {"ok": False, "error": "compute_provider_unconfigured", "message": "Provisioning is disabled until a supported provider account and least-privilege API credential are configured."}

    def delete_instance(self, provider_id: str) -> dict[str, Any]:
        return {"ok": False, "error": "compute_provider_unconfigured"}


class DisabledBuildRunner:
    def status(self) -> AdapterStatus:
        return AdapterStatus("build_runner", False, False, "An isolated remote build runner is not configured.")

    def submit_build(self, request: dict[str, Any]) -> dict[str, Any]:
        return {"ok": False, "error": "isolated_build_runner_unconfigured", "message": "Untrusted customer code is never executed on the ZEVIX control-plane host."}


class DisabledObjectStorage:
    def status(self) -> AdapterStatus:
        return AdapterStatus("object_storage", False, False, "Off-site backup storage is not configured.")

    def put_encrypted_backup(self, name: str, content: bytes) -> dict[str, Any]:
        return {"ok": False, "error": "offsite_storage_unconfigured"}


class ManualPaymentReviewOnly:
    def status(self) -> AdapterStatus:
        return AdapterStatus("payment", False, False, "No verified merchant API or signed payment webhook is configured; manual review only.")

    def verify(self, reference: str, amount_minor: int, currency: str) -> dict[str, Any]:
        return {"ok": False, "error": "automatic_payment_verification_unavailable", "message": "An email notification or customer-supplied reference is not payment proof."}


COMPUTE: ComputeProvider = DisabledComputeProvider()
BUILDS: BuildRunner = DisabledBuildRunner()
OBJECT_STORAGE: ObjectStorage = DisabledObjectStorage()
PAYMENTS: PaymentVerifier = ManualPaymentReviewOnly()


def adapter_status() -> dict[str, dict[str, Any]]:
    adapters = (COMPUTE.status(), BUILDS.status(), OBJECT_STORAGE.status(), PAYMENTS.status())
    return {item.name: {"configured": item.configured, "enabled": item.enabled, "reason": item.reason} for item in adapters}
