"""Streamable HTTP with the official SDK and the same validated wire objects as HTTP."""

from mcp.server import Server
from mcp_types import CallToolResult, ListToolsResult, TextContent, Tool, ToolAnnotations
from pydantic import ValidationError

from .models import ListInput
from .storage import Problem, packed


def build_mcp(runtime):
    tools = {
        "physical_list": Tool(name="physical_list", description="List available devices, capabilities and busy resources.",
                              input_schema=ListInput.model_json_schema(), annotations=ToolAnnotations(read_only_hint=True)),
    }

    async def list_tools(context, params):
        return ListToolsResult(tools=list(tools.values()))

    async def call_tool(context, params):
        try:
            if params.name != "physical_list":
                raise Problem("INVALID_ARGUMENT", "Unknown tool", status=422)
            result = runtime().registry.inventory(ListInput.model_validate(params.arguments or {}))
        except ValidationError as error:
            result = Problem("INVALID_ARGUMENT", error.errors(include_input=False)[0]["msg"], status=422).response()
        except Problem as error:
            result = error.response()
        return CallToolResult(content=[TextContent(type="text", text=packed(result))],
                              structured_content=result, is_error=not result["ok"])

    return Server("PhysicalOS", version="0.1.0", on_list_tools=list_tools, on_call_tool=call_tool,
                  get_tool_input_schema=lambda name: tools[name].input_schema if name in tools else None)
