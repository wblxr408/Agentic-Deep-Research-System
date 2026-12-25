"""Optional stdio MCP. Computes two user-supplied rates without network or file access."""

from mcp.server.fastmcp import FastMCP
from app.rate_comparison import compare

server = FastMCP("adrs-metrics")


@server.tool()
def compare_rates(query: str) -> dict:
    """Compare counts on a common basis. Input: adrs-metrics:compare_rates 10/100 15/100."""
    return compare(query)


if __name__ == "__main__":
    server.run(transport="stdio")
