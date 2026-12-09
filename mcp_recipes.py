"""Streamable HTTP MCP for public recipe queries."""
from __future__ import annotations

import json
import os

from dotenv import load_dotenv
from mcp.server.fastmcp import FastMCP

import recipe_api
from kitchen import ROOT, KitchenError

load_dotenv(ROOT / ".env")
server = FastMCP("Public Recipe Search", host="127.0.0.1",
                 port=int(os.getenv("PANTRY_MCP_PORT", "8765")), json_response=True, stateless_http=True)


@server.tool()
def find_public_recipes(ingredient_name: str, provider: str = "themealdb") -> str:
    """Search TheMealDB public recipes without a personal account."""
    return json.dumps(recipe_api.cached_search(ingredient_name, provider), ensure_ascii=False)


@server.tool()
def public_recipe_details(meal_id: str) -> str:
    """Look up a TheMealDB recipe's ingredients and original instructions."""
    try:
        result = recipe_api.lookup(meal_id)
    except recipe_api.PublicRecipeConnectionError as error:
        result = {"live": False, "source": "TheMealDB", "message": str(error),
                  "browser_fallback": error.browser_fallback}
    except KitchenError as error:
        # An upstream no-data/auth/availability result is useful application
        # data, not a broken MCP transport or a reason to repeat the request.
        result = {"live": False, "source": "TheMealDB", "message": str(error),
                  "error_code": "unavailable"}
    return json.dumps(result, ensure_ascii=False)


if __name__ == "__main__":
    server.run(transport="streamable-http")
