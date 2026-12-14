"""Offline MCP adapter contracts, without importing the optional MAF runtime."""
import importlib.util
import json
import os
from contextlib import asynccontextmanager
from pathlib import Path
from types import ModuleType, SimpleNamespace
import unittest
from unittest.mock import AsyncMock, MagicMock, Mock, patch

import recipe_api
from kitchen import KitchenError


SEARCH = {
    "source": "TheMealDB", "live": False, "cached": True,
    "cache_status": "fresh", "message": "Cached public recipe fixture",
    "results": [{"id": "52912", "name": "Public beef stew", "source": "TheMealDB"}],
}
DETAIL = {
    "source": "TheMealDB", "live": True, "cached": False,
    "name": "Public beef stew", "ingredients": [], "steps": ["Cook fully."],
}


def load_adapter():
    """Keep optional framework imports and fake transports local to this module."""
    framework = ModuleType("agent_framework")
    for name in ("Agent", "Content", "FileSkillsSource", "MCPStdioTool",
                 "MCPStreamableHTTPTool", "Message", "SkillsProvider",
                 "WorkflowBuilder", "WorkflowContext", "executor", "tool"):
        setattr(framework, name, object)
    httpx = ModuleType("httpx")
    httpx.AsyncClient = MagicMock(name="AsyncClient")
    httpx.Timeout = MagicMock(name="Timeout")
    path = Path(__file__).resolve().parents[1] / "maf_app.py"
    spec = importlib.util.spec_from_file_location("_maf_adapter_test_target", path)
    module = importlib.util.module_from_spec(spec)
    with patch.dict("sys.modules", {"agent_framework": framework, "httpx": httpx}):
        spec.loader.exec_module(module)
    module._test_httpx = httpx
    return module


def load_recipe_server():
    """Import public MCP tool functions with no server or dotenv side effects."""
    dotenv = ModuleType("dotenv")
    dotenv.load_dotenv = lambda *args, **kwargs: None
    fastmcp = ModuleType("mcp.server.fastmcp")
    fastmcp.FastMCP = lambda *args, **kwargs: SimpleNamespace(tool=lambda: lambda function: function)
    path = Path(__file__).resolve().parents[1] / "mcp_recipes.py"
    spec = importlib.util.spec_from_file_location("_mcp_recipe_server_test_target", path)
    module = importlib.util.module_from_spec(spec)
    with patch.dict("sys.modules", {"dotenv": dotenv, "mcp": ModuleType("mcp"),
                                   "mcp.server": ModuleType("mcp.server"),
                                   "mcp.server.fastmcp": fastmcp}):
        spec.loader.exec_module(module)
    return module


class McpAdapterTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.adapter = load_adapter()
        self.environment = patch.dict(os.environ, {"PANTRY_RECIPE_MCP_URL": "http://127.0.0.1:8765/mcp",
                                                   "PANTRY_MCP_PORT": "8765"})
        self.environment.start()
        self.addCleanup(self.environment.stop)
        self.network_guard = patch("recipe_api.urlopen", side_effect=AssertionError("real network forbidden"))
        self.network_guard.start()
        self.addCleanup(self.network_guard.stop)

    def test_local_mcp_uses_default_or_explicit_service_port(self):
        with patch.dict(os.environ):
            os.environ.pop("PANTRY_MCP_PORT", None)
            self.assertTrue(self.adapter._local_recipe_mcp("http://127.0.0.1:8765/mcp"))
            self.assertFalse(self.adapter._local_recipe_mcp("http://127.0.0.1:8766/mcp"))
        with patch.dict(os.environ, {"PANTRY_MCP_PORT": "8766"}):
            for host in ("127.0.0.1", "localhost", "[::1]"):
                with self.subTest(host=host):
                    self.assertTrue(self.adapter._local_recipe_mcp(f"http://{host}:8766/mcp"))
            self.assertFalse(self.adapter._local_recipe_mcp("http://127.0.0.1:8765/mcp"))

    def test_local_mcp_rejects_invalid_ports_and_nonlocal_or_modified_endpoints(self):
        for value in ("", "bad", "8765.0", "0", "65536"):
            with self.subTest(environment_port=value), patch.dict(os.environ, {"PANTRY_MCP_PORT": value}):
                self.assertFalse(self.adapter._local_recipe_mcp("http://127.0.0.1:8765/mcp"))
        for url in ("http://127.0.0.1:bad/mcp", "http://127.0.0.1:65536/mcp", "http://[::1",
                    "https://outside.example:8765/mcp", "http://127.0.0.1.example:8765/mcp",
                    "http://user:pass@127.0.0.1:8765/mcp", "http://127.0.0.1:8765/mcp?query=1",
                    "http://127.0.0.1:8765/mcp#fragment", "http://127.0.0.1:8765/other"):
            with self.subTest(url=url):
                self.assertFalse(self.adapter._local_recipe_mcp(url))

    def fake_server(self, payload=None, error=None):
        server = SimpleNamespace(call_tool=AsyncMock(side_effect=error, return_value=json.dumps(payload)))
        calls = []

        @asynccontextmanager
        async def connect(tool_name, url):
            calls.append((tool_name, url))
            yield server

        self.adapter._recipe_mcp = connect
        return server, calls

    async def test_search_preserves_cached_data_and_calls_maf_with_keyword_arguments(self):
        server, calls = self.fake_server(SEARCH)
        with patch("recipe_api.cached_search", side_effect=AssertionError("direct fallback must not run")):
            result = await self.adapter.remote_search("牛肉")
        server.call_tool.assert_awaited_once_with("find_public_recipes", ingredient_name="牛肉", provider="themealdb")
        self.assertEqual(calls, [("find_public_recipes", "http://127.0.0.1:8765/mcp")])
        self.assertEqual(result, {**SEARCH, "transport": "HTTP MCP"})

    async def test_details_use_mcp_and_preserve_public_recipe_fields(self):
        server, calls = self.fake_server(DETAIL)
        with patch("recipe_api.lookup", side_effect=AssertionError("direct fallback must not run")):
            result = await self.adapter.remote_details("52912")
        server.call_tool.assert_awaited_once_with("public_recipe_details", meal_id="52912")
        self.assertEqual(calls[0][0], "public_recipe_details")
        self.assertEqual(result, {**DETAIL, "transport": "HTTP MCP"})

    async def test_valid_details_browser_recovery_envelope_is_not_a_broken_mcp_connection(self):
        payload = {"source": "TheMealDB", "live": False,
                   "message": "Temporary public recipe connection failure",
                   "browser_fallback": {"meal_id": "52912", "key": "1"}}
        self.fake_server(payload)
        with patch("recipe_api.lookup", side_effect=AssertionError("valid envelope must not be retried")):
            result = await self.adapter.remote_details("52912")
        self.assertEqual(result, {**payload, "transport": "HTTP MCP"})

    async def test_tool_failure_falls_back_to_direct_search(self):
        self.fake_server(error=RuntimeError("transport fixture"))
        with patch("recipe_api.cached_search", return_value=SEARCH) as direct:
            result = await self.adapter.remote_search("牛肉", "themealdb")
        direct.assert_called_once_with("牛肉", "themealdb")
        self.assertEqual(result["transport"], "直接 API")
        self.assertEqual(result["source"], SEARCH["source"])
        self.assertEqual(result["results"], SEARCH["results"])
        self.assertIn(SEARCH["message"], result["message"])

    async def test_tool_failure_falls_back_to_direct_details(self):
        self.fake_server(error=RuntimeError("transport fixture"))
        with patch("recipe_api.lookup", return_value=DETAIL) as direct:
            result = await self.adapter.remote_details("52912")
        direct.assert_called_once_with("52912")
        self.assertEqual(result["transport"], "直接 API")
        self.assertEqual(result["name"], DETAIL["name"])

    async def test_direct_details_browser_exception_propagates_unchanged(self):
        self.fake_server(error=RuntimeError("transport fixture"))
        expected = recipe_api.PublicRecipeConnectionError("temporary fixture", "52912")
        with patch("recipe_api.lookup", side_effect=expected):
            with self.assertRaises(recipe_api.PublicRecipeConnectionError) as failure:
                await self.adapter.remote_details("52912")
        self.assertIs(failure.exception, expected)
        self.assertEqual(failure.exception.browser_fallback, {"meal_id": "52912", "key": "1"})

    async def test_absent_url_uses_direct_apis_without_mcp(self):
        os.environ.pop("PANTRY_RECIPE_MCP_URL", None)
        self.adapter._recipe_mcp = MagicMock(side_effect=AssertionError("no MCP URL was configured"))
        with patch("recipe_api.cached_search", return_value=SEARCH) as search, patch("recipe_api.lookup", return_value=DETAIL) as lookup:
            found = await self.adapter.remote_search("牛肉")
            detail = await self.adapter.remote_details("52912")
        search.assert_called_once_with("牛肉", None)
        lookup.assert_called_once_with("52912")
        self.assertEqual(found, {**SEARCH, "transport": "直接 API"})
        self.assertEqual(detail, {**DETAIL, "transport": "直接 API"})

    async def test_malformed_mcp_json_is_not_reported_as_success(self):
        server, _ = self.fake_server()
        server.call_tool.return_value = "not JSON"
        with patch("recipe_api.cached_search", return_value=SEARCH):
            result = await self.adapter.remote_search("牛肉")
        self.assertEqual(result["transport"], "直接 API")

    def test_raw_mcp_is_error_is_rejected_even_when_content_is_valid_json(self):
        result = SimpleNamespace(isError=True, content=[SimpleNamespace(text=json.dumps(SEARCH))])
        with self.assertRaises(KitchenError):
            self.adapter.public_result(result)

    def test_raw_successful_mcp_result_is_decoded(self):
        result = SimpleNamespace(isError=False, content=[SimpleNamespace(text=json.dumps(SEARCH))])
        self.assertEqual(self.adapter.public_result(result), SEARCH)

    def test_structured_mcp_result_preserves_the_original_payload(self):
        result = SimpleNamespace(isError=False, structuredContent=SEARCH, content=[])
        self.assertEqual(self.adapter.public_result(result), SEARCH)

    async def test_fixed_loopback_client_ignores_proxy_environment_only_locally(self):
        # Use a fresh adapter so this test exercises the real contextmanager,
        # while both HTTP and MAF transports remain local mocks.
        adapter = self.adapter
        client = object()
        http_context = MagicMock()
        http_context.__aenter__ = AsyncMock(return_value=client)
        http_context.__aexit__ = AsyncMock(return_value=False)
        adapter._test_httpx.AsyncClient.return_value = http_context
        tool_context = MagicMock()
        tool_context.__aenter__ = AsyncMock(return_value="connected tool")
        tool_context.__aexit__ = AsyncMock(return_value=False)
        adapter.MCPStreamableHTTPTool = MagicMock(return_value=tool_context)

        with patch.dict("sys.modules", {"httpx": adapter._test_httpx}):
            async with adapter._recipe_mcp("find_public_recipes", "http://127.0.0.1:8765/mcp") as connected:
                self.assertEqual(connected, "connected tool")
        self.assertFalse(adapter._test_httpx.AsyncClient.call_args.kwargs["trust_env"])
        self.assertNotEqual(adapter._test_httpx.AsyncClient.call_args.kwargs.get("verify"), False)
        self.assertIs(adapter.MCPStreamableHTTPTool.call_args.kwargs["http_client"], client)

    async def test_external_mcp_keeps_normal_transport_policy(self):
        tool_context = MagicMock()
        tool_context.__aenter__ = AsyncMock(return_value="connected tool")
        tool_context.__aexit__ = AsyncMock(return_value=False)
        self.adapter.MCPStreamableHTTPTool = MagicMock(return_value=tool_context)
        async with self.adapter._recipe_mcp("find_public_recipes", "https://recipes.example.org/mcp"):
            pass
        self.adapter._test_httpx.AsyncClient.assert_not_called()
        self.assertNotIn("http_client", self.adapter.MCPStreamableHTTPTool.call_args.kwargs)

    async def test_recipe_agent_mounts_only_public_tools_and_reports_completed_model_call(self):
        adapter = self.adapter
        events = []
        server = SimpleNamespace(functions=[object()], call_tool=AsyncMock())
        tool_context = MagicMock()
        tool_context.__aenter__ = AsyncMock(side_effect=lambda *_args: events.append("connect") or server)
        tool_context.__aexit__ = AsyncMock(side_effect=lambda *_: events.append("disconnect"))
        adapter.MCPStreamableHTTPTool = MagicMock(return_value=tool_context)
        result = SimpleNamespace(text="找到豆腐食譜", messages=[SimpleNamespace(contents=[
            SimpleNamespace(type="function_call", name="meals_by_ingredient", call_id="completed",
                            parse_arguments=Mock(return_value={"ingredient": "豆腐"})),
            SimpleNamespace(type="function_result", call_id="completed", exception=None),
            SimpleNamespace(type="function_call", name="get_meal", call_id="failed",
                            parse_arguments=Mock(return_value={"id": "52947"})),
            SimpleNamespace(type="function_result", call_id="failed", exception="unavailable"),
        ])])
        async def model_run(*_args, **_kwargs):
            events.append("run")
            middleware, = adapter.Agent.call_args.kwargs["middleware"]
            context = SimpleNamespace(function=SimpleNamespace(name="meals_by_ingredient"),
                                      arguments={"ingredient": "豆腐"}, metadata={"call_id": "completed"})
            await middleware(context, AsyncMock())
            self.assertEqual(context.arguments, {"ingredient": "tofu"})
            return result

        agent = SimpleNamespace(run=AsyncMock(side_effect=model_run))
        agent_context = MagicMock()
        agent_context.__aenter__ = AsyncMock(return_value=agent)
        agent_context.__aexit__ = AsyncMock(return_value=False)
        adapter.Agent = MagicMock(return_value=agent_context)

        framework = SimpleNamespace(function_middleware=lambda function: function)
        with (patch.dict(os.environ, {"PANTRY_AGENT_MCP_URL": adapter.PIPEWORX_RECIPE_MCP_URL}),
              patch.dict("sys.modules", {"agent_framework": framework}),
              patch.object(adapter, "provider", return_value=object())):
            answer = await adapter.ask_recipe_agent("  找豆腐食譜  ")

        self.assertEqual(events, ["connect", "run", "disconnect"])
        agent.run.assert_awaited_once_with("找豆腐食譜", tools=server, options={})
        server.call_tool.assert_not_awaited()
        tool_options = adapter.MCPStreamableHTTPTool.call_args.kwargs
        self.assertEqual(tool_options["url"], adapter.PIPEWORX_RECIPE_MCP_URL)
        self.assertEqual(tool_options["allowed_tools"], ["meals_by_ingredient", "search_meals", "get_meal"])
        self.assertFalse(tool_options["load_prompts"])
        self.assertIn("豆腐 = tofu", adapter.Agent.call_args.kwargs["instructions"])
        self.assertEqual(answer, {"text": "找到豆腐食譜", "transport": "遠端 HTTP MCP",
                                  "tools_used": ["meals_by_ingredient"], "mcp_host": "gateway.pipeworx.io",
                                  "tool_calls": [{"name": "meals_by_ingredient",
                                                  "arguments": {"ingredient": "豆腐"},
                                                  "sent_arguments": {"ingredient": "tofu"}}]})

    async def test_recipe_agent_follows_a_successful_search_with_the_requested_details(self):
        def tool_turn(name, call_id, text):
            return SimpleNamespace(text=text, messages=[SimpleNamespace(contents=[
                SimpleNamespace(type="function_call", name=name, call_id=call_id,
                                parse_arguments=Mock(return_value={"id": "52947"})),
                SimpleNamespace(type="function_result", call_id=call_id, exception=None),
            ])])

        adapter = self.adapter
        details = SimpleNamespace(name="get_meal")
        server = SimpleNamespace(functions=[SimpleNamespace(name="meals_by_ingredient"), details])
        async_context = MagicMock()
        async_context.__aenter__ = AsyncMock(return_value=server)
        async_context.__aexit__ = AsyncMock(return_value=False)
        adapter.MCPStreamableHTTPTool = MagicMock(return_value=async_context)
        session = object()
        agent = SimpleNamespace(create_session=Mock(return_value=session), run=AsyncMock(side_effect=[
            tool_turn("meals_by_ingredient", "search", "找到豬肉食譜"),
            tool_turn("get_meal", "detail", "豬排丼的做法"),
        ]))
        agent_context = MagicMock()
        agent_context.__aenter__ = AsyncMock(return_value=agent)
        agent_context.__aexit__ = AsyncMock(return_value=False)
        adapter.Agent = MagicMock(return_value=agent_context)
        framework = SimpleNamespace(function_middleware=lambda function: function)
        with (patch.dict("sys.modules", {"agent_framework": framework}),
              patch.object(adapter, "provider", return_value=object())):
            answer = await adapter._ask_recipe_mcp("找豬肉料理看看做法", adapter.PIPEWORX_RECIPE_MCP_URL)

        self.assertEqual(answer["text"], "豬排丼的做法")
        self.assertEqual(answer["tools_used"], ["meals_by_ingredient", "get_meal"])
        self.assertTrue(all(call.kwargs["session"] is session for call in agent.run.await_args_list))
        self.assertEqual(agent.run.await_args_list[1].kwargs["tools"], [details])

    async def test_recipe_agent_requires_model_and_rejects_plaintext_remote_endpoint(self):
        adapter = self.adapter
        with patch.dict(os.environ, {"PANTRY_AGENT_MCP_URL": "http://recipes.example.org/mcp"}), \
                patch.object(adapter, "provider") as get_provider:
            with self.assertRaisesRegex(KitchenError, "HTTPS"):
                await adapter.ask_recipe_agent("找豆腐食譜")
            get_provider.assert_not_called()

        with patch.dict(os.environ, {"PANTRY_AGENT_MCP_URL": ""}), \
                patch.object(adapter, "provider", return_value=None):
            with self.assertRaisesRegex(KitchenError, "Azure 或 Ollama"):
                await adapter.ask_recipe_agent("找豆腐食譜")

    async def test_recipe_agent_uses_local_mcp_when_remote_connection_fails(self):
        adapter = self.adapter
        local_url = "http://127.0.0.1:8765/mcp"
        seen = []
        local = SimpleNamespace(functions=[object()])
        result = SimpleNamespace(text="可以做番茄炒蛋", messages=[SimpleNamespace(contents=[
            SimpleNamespace(type="function_call", name="find_public_recipes", call_id="local-recipe",
                            parse_arguments=Mock(return_value={"ingredient_name": "番茄"})),
            SimpleNamespace(type="function_result", call_id="local-recipe", exception=None),
        ])])
        agent_context = MagicMock()
        agent_context.__aenter__ = AsyncMock(return_value=SimpleNamespace(run=AsyncMock(return_value=result)))
        agent_context.__aexit__ = AsyncMock(return_value=False)

        @asynccontextmanager
        async def connect(tools, url):
            seen.append((tools, url))
            if url != local_url:
                raise TimeoutError("remote MCP fixture")
            yield local

        framework = SimpleNamespace(function_middleware=lambda function: function)
        with (patch.dict(os.environ, {"PANTRY_AGENT_MCP_URL": adapter.PIPEWORX_RECIPE_MCP_URL,
                                    "PANTRY_RECIPE_MCP_URL": local_url, "PANTRY_MCP_PORT": "8765"}),
              patch.dict("sys.modules", {"agent_framework": framework}),
              patch.object(adapter, "Agent", return_value=agent_context),
              patch.object(adapter, "_recipe_mcp", new=connect),
              patch.object(adapter, "provider", return_value=object())):
            answer = await adapter.ask_recipe_agent("找番茄料理兩人份")

        self.assertEqual([url for _, url in seen], [adapter.PIPEWORX_RECIPE_MCP_URL, local_url])
        self.assertEqual(answer["transport"], "本機 HTTP MCP")
        self.assertEqual(answer["tools_used"], ["find_public_recipes"])
        self.assertTrue(answer["mcp_fallback"])

    async def test_recipe_agent_reports_model_failure_without_retrying_it_through_mcp(self):
        adapter = self.adapter
        local = "http://127.0.0.1:8765/mcp"
        seen = []

        @asynccontextmanager
        async def connect(_tools, url):
            seen.append(url)
            yield SimpleNamespace(functions=[object()])

        model = SimpleNamespace(run=AsyncMock(side_effect=RuntimeError("model fixture")))
        agent = MagicMock()
        agent.__aenter__ = AsyncMock(return_value=model)
        agent.__aexit__ = AsyncMock(return_value=False)
        with (patch.dict(os.environ, {"PANTRY_AGENT_MCP_URL": "https://recipes.example.org/mcp",
                                    "PANTRY_RECIPE_MCP_URL": local, "PANTRY_MCP_PORT": "8765"}),
              patch.object(adapter, "Agent", return_value=agent),
              patch.object(adapter, "_recipe_mcp", new=connect),
              patch.object(adapter, "provider", return_value=object())):
            with self.assertRaisesRegex(KitchenError, "模型暫時無法回覆"):
                await adapter.ask_recipe_agent("找番茄料理兩人份")
        self.assertEqual(seen, ["https://recipes.example.org/mcp"])

    def test_server_encodes_browser_recovery_as_valid_application_data(self):
        server = load_recipe_server()
        error = recipe_api.PublicRecipeConnectionError("temporary fixture", "52912")
        with patch("recipe_api.lookup", side_effect=error):
            result = json.loads(server.public_recipe_details("52912"))
        self.assertFalse(result["live"])
        self.assertEqual(result["source"], "TheMealDB")
        self.assertEqual(result["browser_fallback"], {"meal_id": "52912", "key": "1"})

    def test_server_encodes_unavailable_recipe_without_raising_a_tool_error(self):
        server = load_recipe_server()
        with patch("recipe_api.lookup", side_effect=KitchenError("Unavailable fixture")):
            result = json.loads(server.public_recipe_details("52912"))
        self.assertFalse(result["live"])
        self.assertEqual(result["error_code"], "unavailable")
        self.assertNotIn("browser_fallback", result)


if __name__ == "__main__":
    unittest.main()
