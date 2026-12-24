"""Fail-closed decision: approval needs every check to have run and none to have found anything."""

from collections.abc import Mapping

from app.models import Code, Decision, Finding

REQUIRED = ("mandatory", "confidence", "vat", "totals", "duplicate", "order", "booking")


def decide(results: Mapping[str, list[Finding] | None]) -> tuple[Decision, list[Finding]]:
    """None, or a check that is absent, means it could not be completed."""
    findings = [finding for found in results.values() for finding in found or []]
    findings += [Finding(code=Code.PROCESSING_ERROR, message=f"Check '{name}' could not be completed")
                 for name in REQUIRED if results.get(name) is None]  # fmt: skip
    return (Decision.REVIEW if findings else Decision.AUTO_APPROVE), findings
