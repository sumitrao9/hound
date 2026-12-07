"""MCP server exposing Hound's budgeted browser tools.

Deliberately exposes a *small* tool set. Every tool definition is loaded into the
model's context on every turn, so a server that publishes 71 tools costs the
agent thousands of tokens before it has done anything. Hound publishes seven,
and each one takes an explicit ``max_tokens`` budget.

The separate design goal from the token budget: a model should never be told a
selector "probably works". Every response states what was verified.
"""

from __future__ import annotations

import logging
import os
from typing import Any

from mcp.server import Server
from mcp.server.stdio import stdio_server
from mcp.types import CallToolResult, ListToolsResult, TextContent, Tool
from playwright.async_api import Browser, BrowserContext, Page

from hound.core.budget import Budget, Profile, estimate_tokens
from hound.core.engine import BudgetedBrowser
from hound.healing.selectors import SelectorStore

_log = logging.getLogger(__name__)

SERVER_NAME = "hound"
DEFAULT_DB = os.environ.get("HOUND_DB", "hound-selectors.db")
MAX_BUDGET_TOKENS = int(os.environ.get("HOUND_MAX_BUDGET", "20000"))
DEFAULT_BUDGET_TOKENS = int(os.environ.get("HOUND_DEFAULT_BUDGET", "1200"))

def prop(name: str, type: str, description: str, **extra: Any) -> tuple[str, dict[str, Any]]:
    schema: dict[str, Any] = {"type": type, "description": description}
    schema.update(extra)
    return name, schema


def budget_prop() -> tuple[str, dict[str, Any]]:
    return prop(
        "max_tokens", "integer",
        f"Token ceiling. Default {DEFAULT_BUDGET_TOKENS}.",
        default=DEFAULT_BUDGET_TOKENS, maximum=MAX_BUDGET_TOKENS,
    )


def profile_prop(default: Profile = Profile.BALANCED) -> tuple[str, dict[str, Any]]:
    return prop(
        "profile", "string",
        "How much of the page to return. Default balanced.",
        enum=[p.value for p in Profile], default=default.value,
    )


TOOLS = [
    Tool(
        name="browser_open",
        description=(
            "Open a URL and return a budgeted page snapshot. Use this instead of a "
            "raw fetch when the page is rendered client-side or needs a real browser."
        ),
        input_schema={
            "type": "object",
            "properties": dict([
                prop("url", "string", "Absolute URL to open."),
                budget_prop(),
                profile_prop(),
                prop("wait_until", "string", "How long to wait for the page.",
                     enum=["load", "domcontentloaded", "networkidle"], default="load"),
            ]),
            "required": ["url"],
        },
    ),
    Tool(
        name="browser_snapshot",
        description=(
            "Re-read the current page. Returns only what changed since the last call "
            "unless the page navigated, so this is cheap to call after an action. "
            "Set full_snapshot=true after a navigation to get every element ref."
        ),
        input_schema={
            "type": "object",
            "properties": dict([
                budget_prop(),
                profile_prop(),
                prop("full_snapshot", "boolean", "Return every element ref.", default=False),
            ]),
        },
    ),
    Tool(
        name="browser_act",
        description=(
            "Click, type into, select from, or press a key on an element addressed by "
            "ref (e1, e2) or CSS selector. Returns a compact confirmation plus whatever "
            "changed on the page."
        ),
        input_schema={
            "type": "object",
            "properties": dict([
                prop("action", "string", "Action to perform.",
                     enum=["click", "fill", "press", "select", "hover"]),
                prop("target", "string", "Element ref (e3) or CSS selector."),
                prop("value", "string", "Text for fill, key for press, option for select."),
                budget_prop(),
                profile_prop(default=Profile.MINIMAL),
            ]),
            "required": ["action", "target"],
        },
    ),
    Tool(
        name="browser_find",
        description=(
            "Locate elements by accessible name, role or text and return their refs. "
            "Use this when you know what you want to click but not where it is, which "
            "avoids paying for a full page snapshot."
        ),
        input_schema={
            "type": "object",
            "properties": dict([
                prop("text", "string", "Substring of the accessible name."),
                prop("role", "string", "Optional role filter, e.g. link, button."),
                prop("limit", "integer", "Maximum number of refs to return.",
                     default=10, maximum=50),
            ]),
            "required": ["text"],
        },
    ),
    Tool(
        name="browser_extract",
        description=(
            "Pull structured records out of the page using a field -> CSS selector map. "
            "Reports a confidence level and a verified flag so you can tell a successful "
            "extraction from an empty one."
        ),
        input_schema={
            "type": "object",
            "properties": dict([
                prop("root", "string", "Repeating container selector, e.g. 'li.job'."),
                prop("fields", "object", "Map of output field name to CSS selector.",
                     additionalProperties={"type": "string"}),
                budget_prop(),
            ]),
            "required": ["root", "fields"],
        },
    ),
    Tool(
        name="browser_heal",
        description=(
            "Repair a broken selector against the live page. Returns the replacement only "
            "if it was verified to match a real, actionable element. Verified repairs are "
            "remembered per site, so later runs on the same site start already fixed."
        ),
        input_schema={
            "type": "object",
            "properties": dict([
                prop("selector", "string", "The selector that stopped working."),
                prop("logical_key", "string", "Stable name for this selector, e.g. 'search_button'."),  # noqa: E501
            ]),
            "required": ["selector", "logical_key"],
        },
    ),
    Tool(
        name="browser_budget_report",
        description=(
            "Return token spend for the current session. Use this to check whether a "
            "flow is running expensive before adding more steps."
        ),
        input_schema={"type": "object", "properties": {}},
    ),
    Tool(
        name="browser_screenshot",
        description=(
            "Capture a JPEG screenshot of the page or a specific element. Returns base64 "
            "image data when within the token budget, otherwise returns size metadata so "
            "you can increase max_tokens. Use for visual verification or debugging."
        ),
        input_schema={
            "type": "object",
            "properties": dict([
                prop("selector", "string", "Optional CSS selector to capture a specific element."),
                prop("full_page", "boolean", "Capture the full scrollable page.", default=False),
                prop("quality", "integer", "JPEG quality 20-95.", default=60, minimum=20, maximum=95),
                budget_prop(),
            ]),
        },
    ),
    Tool(
        name="browser_eval",
        description=(
            "Evaluate JavaScript in the page context and return the result (budgeted). "
            "Use for extracting data not reachable via selectors, reading page state, "
            "or triggering app-specific behavior. The script runs as a function body; "
            "return a value to capture it."
        ),
        input_schema={
            "type": "object",
            "properties": dict([
                prop("script", "string", "JavaScript expression or function body to evaluate, e.g. '() => document.title'."),
                prop("arg", "object", "Optional argument passed to the script function."),
                budget_prop(),
            ]),
            "required": ["script"],
        },
    ),
    Tool(
        name="browser_wait",
        description=(
            "Wait for a selector, visible text, or a short delay. Use after actions that "
            "trigger async UI updates before taking a snapshot."
        ),
        input_schema={
            "type": "object",
            "properties": dict([
                prop("selector", "string", "CSS selector to wait for."),
                prop("text", "string", "Visible text to wait for."),
                prop("state", "string", "Wait state for selector/text.",
                     enum=["attached", "detached", "visible", "hidden"], default="visible"),
                prop("timeout_ms", "integer", "Timeout in milliseconds.", default=10000, minimum=100, maximum=60000),
                budget_prop(),
            ]),
        },
    ),
    Tool(
        name="browser_content",
        description=(
            "Return cleaned, budgeted text content from the page or a specific element. "
            "Cheaper than a full snapshot when you only need readable text."
        ),
        input_schema={
            "type": "object",
            "properties": dict([
                prop("selector", "string", "Optional CSS selector to scope extraction."),
                prop("clean", "boolean", "Collapse excess whitespace.", default=True),
                budget_prop(),
            ]),
        },
    ),
    Tool(
        name="browser_scroll",
        description="Scroll the page or a specific element up or down.",
        input_schema={
            "type": "object",
            "properties": dict([
                prop("direction", "string", "Scroll direction.", enum=["up", "down"], default="down"),
                prop("amount", "integer", "Pixels to scroll.", default=600, minimum=50, maximum=5000),
                prop("selector", "string", "Optional scrollable element selector."),
                budget_prop(),
            ]),
        },
    ),
    Tool(
        name="browser_pdf",
        description=(
            "Generate a PDF of the current page. Returns base64 PDF data when within the "
            "token budget, otherwise returns size metadata. Chromium only."
        ),
        input_schema={
            "type": "object",
            "properties": dict([
                budget_prop(),
            ]),
        },
    ),
]


class HoundServer:
    """Owns the browser session and the per-session spend counter."""

    def __init__(self, db_path: str | None = None, headless: bool = True):
        self.store = SelectorStore(db_path or DEFAULT_DB)
        self.headless = headless
        self.browser: Browser | None = None
        self.context: BrowserContext | None = None
        self.page: Page | None = None
        self.engine: BudgetedBrowser | None = None
        self.spend: list[dict[str, Any]] = []

    async def start(self) -> None:
        from playwright.async_api import async_playwright

        self._pw = await async_playwright().start()
        self.browser = await self._pw.chromium.launch(headless=self.headless)
        assert self.browser is not None
        self.context = await self.browser.new_context()
        assert self.context is not None
        self.page = await self.context.new_page()
        assert self.page is not None
        self.engine = BudgetedBrowser(
            self.page,
            store=self.store,
            default_budget=Budget(max_tokens=DEFAULT_BUDGET_TOKENS),
        )

    async def stop(self) -> None:
        for closer in (self.context, self.browser):
            if closer is not None:
                try:
                    await closer.close()
                except Exception as exc:
                    _log.debug("failed to close %r: %s", closer, exc)
        if getattr(self, "_pw", None) is not None:
            await self._pw.stop()
        self.store.close()

    def _record(self, tool: str, result: Any) -> None:
        self.spend.append(
            {
                "tool": tool,
                "tokens": result.tokens,
                "profile": result.report.profile_effective.value,
                "truncated": result.report.truncated,
                "ms": result.duration_ms,
            }
        )

    def _budget(self, args: dict) -> Budget:
        raw = int(args.get("max_tokens") or DEFAULT_BUDGET_TOKENS)
        raw = max(64, min(raw, MAX_BUDGET_TOKENS))
        profile = Profile(args["profile"]) if args.get("profile") else Profile.BALANCED
        return Budget(max_tokens=raw, profile=profile)

    # -- tool implementations -------------------------------------------

    async def tool_open(self, args: dict) -> Any:
        budget = self._budget({**args, "profile": args.get("profile", Profile.BALANCED.value)})
        assert self.engine is not None
        result = await self.engine.goto(
            args["url"], wait_until=args.get("wait_until", "load")
        )
        result.report.max_tokens = budget.max_tokens
        self._record("browser_open", result)
        return result

    async def tool_snapshot(self, args: dict) -> Any:
        budget = self._budget(args)
        assert self.engine is not None
        result = await self.engine.snapshot(
            budget=budget, delta=not args.get("full_snapshot", False)
        )
        self._record("browser_snapshot", result)
        return result

    async def tool_act(self, args: dict) -> Any:
        budget = self._budget({**args, "profile": args.get("profile", Profile.MINIMAL.value)})
        assert self.engine is not None
        result = await self.engine.act(
            args["action"],
            args["target"],
            value=args.get("value"),
            budget=budget,
        )
        self._record("browser_act", result)
        return result

    async def tool_find(self, args: dict) -> Any:
        assert self.engine is not None
        state = await self.engine._capture()
        needle = args["text"].lower()
        role = args.get("role")
        limit = int(args.get("limit", 10))
        matches = [
            e.to_compact()
            for e in state.elements
            if needle in e.name.lower() and (role is None or e.role == role)
        ][:limit]
        from hound.core.budget import BudgetReport
        from hound.core.engine import ActionResult

        payload = {"found": len(matches), "matches": matches}
        report = BudgetReport(
            tokens_used=estimate_tokens(payload),
            max_tokens=DEFAULT_BUDGET_TOKENS,
            profile_requested=Profile.BALANCED,
            profile_effective=Profile.BALANCED,
        )
        result = ActionResult(ok=True, data=payload, report=report)
        self._record("browser_find", result)
        return result

    async def tool_extract(self, args: dict) -> Any:
        assert self.engine is not None
        assert self.page is not None
        root = args["root"]
        fields: dict[str, str] = args["fields"]
        limit = 200
        rows: list[dict] = []
        containers = self.page.locator(root)
        total = min(await containers.count(), limit)

        for i in range(total):
            container = containers.nth(i)
            record: dict[str, str | None] = {}
            for name, selector in fields.items():
                try:
                    record[name] = (await container.locator(selector).first.inner_text()).strip()
                except Exception:
                    record[name] = None
            rows.append(record)

        filled = sum(
            1
            for row in rows
            if any(v for k, v in row.items() if k in list(fields)[:1])
        )
        # A record is only "verified" if its primary key field is non-empty.
        # Returning a list of empty objects and calling it success is the single
        # most common failure mode of automated extraction.
        confidence = round(filled / total, 3) if total else 0.0

        from hound.core.engine import ActionResult

        budget = self._budget(args)
        payload = {
            "root": root,
            "count": total,
            "confidence": confidence,
            "verified": confidence >= 0.8 and total > 0,
            "records": rows[:100],
        }
        from hound.core.budget import fit_to_budget

        payload, report = fit_to_budget(payload, budget)
        result = ActionResult(ok=True, data=payload, report=report)
        self._record("browser_extract", result)
        return result

    async def tool_heal(self, args: dict) -> Any:
        assert self.engine is not None
        outcome = await self.engine._heal(args["logical_key"], args["selector"], "click")

        from hound.core.budget import BudgetReport
        from hound.core.engine import ActionResult

        payload = outcome.to_dict()
        report = BudgetReport(
            tokens_used=estimate_tokens(payload),
            max_tokens=DEFAULT_BUDGET_TOKENS,
            profile_requested=Profile.MINIMAL,
            profile_effective=Profile.MINIMAL,
        )
        result = ActionResult(ok=outcome.healed, data=payload, report=report)
        self._record("browser_heal", result)
        return result

    async def tool_report(self, args: dict) -> Any:
        from hound.core.budget import BudgetReport
        from hound.core.engine import ActionResult

        total = sum(row["tokens"] for row in self.spend)
        payload = {
            "total_tokens": total,
            "calls": len(self.spend),
            "average_tokens": round(total / len(self.spend), 1) if self.spend else 0,
            "by_tool": self.spend[-40:],
            "selectors": self.store.stats(),
        }
        report = BudgetReport(
            tokens_used=estimate_tokens(payload),
            max_tokens=DEFAULT_BUDGET_TOKENS,
            profile_requested=Profile.FULL,
            profile_effective=Profile.FULL,
        )
        return ActionResult(ok=True, data=payload, report=report)

    async def tool_screenshot(self, args: dict) -> Any:
        assert self.engine is not None
        budget = self._budget({**args, "profile": args.get("profile", Profile.MINIMAL.value)})
        result = await self.engine.screenshot(
            budget=budget,
            full_page=bool(args.get("full_page", False)),
            selector=args.get("selector"),
            quality=int(args.get("quality", 60)),
        )
        self._record("browser_screenshot", result)
        return result

    async def tool_eval(self, args: dict) -> Any:
        assert self.engine is not None
        budget = self._budget(args)
        result = await self.engine.evaluate(
            script=args["script"],
            arg=args.get("arg"),
            budget=budget,
        )
        self._record("browser_eval", result)
        return result

    async def tool_wait(self, args: dict) -> Any:
        assert self.engine is not None
        budget = self._budget({**args, "profile": args.get("profile", Profile.MINIMAL.value)})
        result = await self.engine.wait_for(
            selector=args.get("selector"),
            text=args.get("text"),
            state=args.get("state", "visible"),
            timeout_ms=int(args.get("timeout_ms", 10000)),
            budget=budget,
        )
        self._record("browser_wait", result)
        return result

    async def tool_content(self, args: dict) -> Any:
        assert self.engine is not None
        budget = self._budget(args)
        result = await self.engine.content(
            budget=budget,
            selector=args.get("selector"),
            clean=bool(args.get("clean", True)),
        )
        self._record("browser_content", result)
        return result

    async def tool_scroll(self, args: dict) -> Any:
        assert self.engine is not None
        budget = self._budget({**args, "profile": args.get("profile", Profile.MINIMAL.value)})
        result = await self.engine.scroll(
            direction=args.get("direction", "down"),
            amount=int(args.get("amount", 600)),
            selector=args.get("selector"),
            budget=budget,
        )
        self._record("browser_scroll", result)
        return result

    async def tool_pdf(self, args: dict) -> Any:
        assert self.engine is not None
        budget = self._budget({**args, "profile": args.get("profile", Profile.MINIMAL.value)})
        result = await self.engine.pdf(budget=budget)
        self._record("browser_pdf", result)
        return result

    async def dispatch(self, name: str, args: dict) -> Any:
        table = {
            "browser_open": self.tool_open,
            "browser_snapshot": self.tool_snapshot,
            "browser_act": self.tool_act,
            "browser_find": self.tool_find,
            "browser_extract": self.tool_extract,
            "browser_heal": self.tool_heal,
            "browser_budget_report": self.tool_report,
            "browser_screenshot": self.tool_screenshot,
            "browser_eval": self.tool_eval,
            "browser_wait": self.tool_wait,
            "browser_content": self.tool_content,
            "browser_scroll": self.tool_scroll,
            "browser_pdf": self.tool_pdf,
        }
        handler = table.get(name)
        if handler is None:
            raise ValueError(f"unknown tool: {name}")
        return await handler(args)


def build_server() -> Server:
    session = HoundServer(headless=os.environ.get("HOUND_HEADLESS", "1") != "0")

    async def on_list_tools(_ctx: Any, _params: Any) -> ListToolsResult:
        return ListToolsResult(tools=TOOLS)

    async def on_call_tool(_ctx: Any, params: Any) -> CallToolResult:
        result = await session.dispatch(params.name, params.arguments or {})
        return CallToolResult(content=[TextContent(type="text", text=result.render())])

    server = Server(SERVER_NAME, on_list_tools=on_list_tools, on_call_tool=on_call_tool)
    server.hound_session = session  # type: ignore[attr-defined]
    return server


async def main() -> None:
    server = build_server()
    session: HoundServer = server.hound_session  # type: ignore[attr-defined]
    await session.start()
    try:
        async with stdio_server() as (read_stream, write_stream):
            await server.run(read_stream, write_stream, server.create_initialization_options())
    finally:
        await session.stop()


if __name__ == "__main__":
    import asyncio

    asyncio.run(main())
