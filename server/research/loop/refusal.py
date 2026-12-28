"""The result of a loop that also says which API error ended it (lead.FallbackLoop asks)."""

from dataclasses import dataclass

from .base import LoopResult


@dataclass
class ApiResult(LoopResult):
    api_status: int | None = None  # the HTTP status of the API call it failed on
