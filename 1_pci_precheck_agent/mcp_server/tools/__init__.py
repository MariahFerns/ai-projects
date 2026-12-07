"""The MCP server's tools, one module per area and risk level. Each module has register(mcp), called by
mcp_server/server.py:

    standards.py   search_pci_standard, search_remediation_playbook               every token
    reviews.py     list_reviews, get_review_results, search_review_documents,     every token
                   find_text_in_review_documents, the precheck resources and the explain_review prompt
    feedback.py    get_assessor_feedback                                          scope precheck:feedback
    jira.py        create_jira_ticket (a WRITE tool)                              scope precheck:write
    analytics.py   run_analytics_sql, search_insights + the analytics schema      scope precheck:analytics

The gated modules register their tools only when token verification is on (server.py passes gated=True):
on stdio FastMCP skips per-tool auth checks, so registering them there would expose them to anyone.
"""
