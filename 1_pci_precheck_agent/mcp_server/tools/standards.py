"""Reference knowledge: the PCI DSS standard and the remediation playbook. Every token."""

from typing import Annotated, Literal

from fastmcp import FastMCP
from pydantic import Field

from agent import lookups
from mcp_server.common import READ_ONLY


def register(mcp: FastMCP) -> None:
    # FastMCP builds each tool's input schema from the type hints (Annotated[..., Field(description=...)]
    # becomes the argument's description) and its description from the docstring: that's all the client's
    # LLM sees when choosing a tool, so both are written for it.

    @mcp.tool(annotations=READ_ONLY)
    def search_pci_standard(
        query: Annotated[str, Field(description="What to look for. May be empty when a requirement is given.")] = "",
        requirement: Annotated[str | None, Field(description='Limit to one requirement, e.g. "12.10" or "12.1.2"')] = None,
        k: Annotated[int, Field(ge=1, le=10, description="How many passages to return")] = 4,
    ) -> str:
        """Search the PCI DSS v4.0.1 standard. Returns the most relevant passages, each labelled with its
        requirement numbers and page."""
        return lookups.standard_passages(query, requirement, k)

    @mcp.tool(annotations=READ_ONLY)
    def search_remediation_playbook(
        query: Annotated[str, Field(description="The gap or topic, e.g. 'policy not reviewed annually'")],
        precheck_id: Annotated[str | None, Field(description='One precheck\'s guidance, e.g. "ISP-02"')] = None,
        section: Annotated[Literal["prechecks", "failure_patterns"], Field(
            description="prechecks: how a client fixes a gap. failure_patterns: known ways the agent goes wrong")] = "prechecks",
        k: Annotated[int, Field(ge=1, le=10)] = 3,
    ) -> str:
        """Search the remediation playbook: what good evidence looks like for each precheck, common gaps, how the
        client fixes them and example wording; or the agent's known failure patterns."""
        return lookups.playbook_text(query, k, precheck_id=precheck_id, section=section)
