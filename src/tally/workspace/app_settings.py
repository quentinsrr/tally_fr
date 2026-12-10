"""Server settings an administrator may change from the web UI.

They are kept in the application database and override .env; everything else (database of .env, keys, paths, providers)
stays in the files of the server.
"""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from tally.config import ClarifyPolicy, Settings


class EditableSettings(BaseModel):
    """None = the value of .env."""

    model_config = ConfigDict(extra="forbid")

    llm_model: str | None = Field(default=None, min_length=1, max_length=200)
    """Model that writes the SQL."""
    llm_answer_model: str | None = Field(default=None, max_length=200)
    """Model that writes the answer ("" = the same as llm_model)."""
    ollama_num_ctx: int | None = Field(default=None, ge=2048, le=262_144)
    ollama_num_gpu: int | None = Field(default=None, ge=-1, le=999)
    ollama_num_batch: int | None = Field(default=None, ge=0, le=4096)
    gpu_slots: int | None = Field(default=None, ge=0, le=64)
    gpu_max_waiting: int | None = Field(default=None, ge=1, le=1000)
    statement_timeout_ms: int | None = Field(default=None, ge=500, le=600_000)
    max_rows: int | None = Field(default=None, ge=1, le=100_000)
    max_corrections: int | None = Field(default=None, ge=0, le=5)
    history_turns: int | None = Field(default=None, ge=0, le=20)
    clarify_policy: ClarifyPolicy | None = None
    session_hours: int | None = Field(default=None, ge=1, le=24 * 30)


EDITABLE = tuple(EditableSettings.model_fields)


def check_overrides(values: dict[str, Any]) -> dict[str, Any]:
    """The overrides that are set (unknown keys and out-of-range values raise ValueError)."""
    checked = EditableSettings.model_validate(values)
    return {k: v for k, v in checked.model_dump().items() if v is not None}


def effective(base: Settings, overrides: dict[str, Any]) -> Settings:
    """Apply the settings edited in the interface over the base settings.

    Args:
        base: Settings from the environment.
        overrides: Edited values.

    Returns:
        The effective settings.
    """
    return base.model_copy(update=check_overrides(overrides)) if overrides else base


def describe(base: Settings, overrides: dict[str, Any]) -> dict[str, Any]:
    """Describe the editable settings with their current and base values (settings screen).

    Args:
        base: Settings from the environment.
        overrides: Edited values.

    Returns:
        The description.
    """
    current = effective(base, overrides)
    return {
        "values": {k: getattr(current, k) for k in EDITABLE},
        "defaults": {k: getattr(base, k) for k in EDITABLE},
        "overridden": sorted(overrides),
    }
