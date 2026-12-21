"""MCP doors for the prospective and retrospective explain tools."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from typing import TYPE_CHECKING, cast

from crawlutron.models.caller_identity import CallerIdentity
from crawlutron.models.explain_request import ExplainRequest
from crawlutron.models.explain_run_request import ExplainRunRequest
from crawlutron.service._admit_gate import gated_explain_url
from crawlutron.service.caller_auth import CallerQuotaAdmission, Tracking
from crawlutron_mcp.tool_results import ToolResult, running_read_answer, tool_result

if TYPE_CHECKING:
    from pydantic import BaseModel

    from crawlutron_mcp.handlers import DoorBinding, DoorEnv


def _caller(door: DoorEnv) -> CallerIdentity:
    """The resolved caller, else the anonymous identity."""
    return door.caller if door.caller is not None else CallerIdentity()


async def explain_url_door(
    payload: BaseModel,
    door: DoorEnv,
    port: Callable[[DoorEnv], CallerQuotaAdmission],
    tracking: Callable[[DoorEnv], Tracking],
) -> ToolResult:
    """Run the prospective explain door under the shared admission-slot gate."""
    return await tool_result(
        gated_explain_url(
            cast("ExplainRequest", payload),
            settings=door.settings,
            caller=_caller(door),
            admission=lambda: port(door),
            tracking=lambda: tracking(door),
        )
    )


async def explain_run_door(
    payload: BaseModel,
    door: DoorEnv,
    door_data: DoorBinding,
    admit_tool: Callable[..., Awaitable[ToolResult]],
    tracking: Callable[[DoorEnv], Tracking],
) -> ToolResult:
    """Run the retrospective explain read through the admitted read shape."""
    core = door_data.core
    if core is None:
        raise ValueError("an explain_run door declares its core")
    explain_payload = cast("ExplainRunRequest", payload)

    async def read(request_id, job_store, result_store, *, caller_id):
        del request_id
        return await core(explain_payload, job_store, result_store, caller_id=caller_id)

    async def work() -> ToolResult:
        return await running_read_answer(
            explain_payload, door.job_store, door.result_store, door.caller, read
        )

    return await admit_tool(
        door.caller,
        0,
        tracking=tracking(door),
        caller_auth=door.caller_auth,
        work=work,
    )


__all__ = ["explain_run_door", "explain_url_door"]
