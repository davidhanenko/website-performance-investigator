import re
from contextlib import asynccontextmanager
from pathlib import Path

from mcp import ClientSession, StdioServerParameters, types
from mcp.client.stdio import stdio_client

from wpi.config import settings
from wpi.evidence.models import Device
from wpi.evidence.trace_extract import insight_names

SERVER = StdioServerParameters(
    command="npx",
    args=["-y", "chrome-devtools-mcp@1.15.0", "--headless", "--isolated",
          "--no-performance-crux", "--no-usage-statistics", "--categoryNetworkMocks"],
)

# throttling and screens close to PageSpeed's, so trace and PSI numbers are comparable
DEVICES: dict[Device, dict] = {
    "mobile": {
        "emulate": {
            "networkConditions": "Slow 4G",
            "cpuThrottlingRate": 4,
            "userAgent": (
                "Mozilla/5.0 (Linux; Android 11; moto g power (2022)) AppleWebKit/537.36 "
                "(KHTML, like Gecko) Chrome/140.0.0.0 Mobile Safari/537.36"
            ),
        },
        "screen": {"width": 412, "height": 823},
    },
    "desktop": {
        "emulate": {
            "networkConditions": "Fast 4G",
            "cpuThrottlingRate": 1,
            "userAgent": (
                "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
                "(KHTML, like Gecko) Chrome/140.0.0.0 Safari/537.36"
            ),
        },
        "screen": {"width": 1350, "height": 940},
    },
}

SELECTED_PAGE = re.compile(r"^(\d+):.*\[selected\]", re.MULTILINE)
INSIGHT_SET = re.compile(r"insight set id: (\S+)")


async def call_text(session: ClientSession, tool: str, args: dict) -> str:
    res = await session.call_tool(tool, args)
    text = res.content[0].text
    # MCP returns tool failures as a result, not an exception
    if res.is_error:
        raise RuntimeError(f"{tool} failed: {text}")
    return text


def first_match(pattern: re.Pattern, text: str, what: str) -> str:
    match = pattern.search(text)
    if not match:
        raise RuntimeError(f"no {what} found in: {text[:200]}")
    return match.group(1)


def trace_path(run_dir: Path, device: Device) -> Path:
    return (run_dir / f"trace-{device}.json.gz").resolve()


# context manager to open a page with the given device and root path
# closes the page and session when exiting the context manager
@asynccontextmanager
async def open_page(device: Device, root: Path):
    setup = DEVICES[device]

    # MCP roots: the folders the server may write to (traces, screenshots)
    async def list_roots(context) -> types.ListRootsResult:
        return types.ListRootsResult(roots=[types.Root(uri=root.resolve().as_uri())])

    # starts npx → MCP server → headless Chrome; leaving the block closes them all
    async with stdio_client(SERVER) as (read, write), ClientSession(
        read, write, list_roots_callback=list_roots
    ) as session:
        await session.initialize()

        pages = await call_text(session, "list_pages", {})
        page = int(first_match(SELECTED_PAGE, pages, "selected page"))

        await call_text(session, "emulate", {"pageId": page, **setup["emulate"]})
        await call_text(session, "resize_page", {"pageId": page, **setup["screen"]})
        yield session, page

async def navigate(session: ClientSession, page: int, url: str) -> None:
    await call_text(session, "navigate_page", {
        "pageId": page, "type": "url", "url": url,
        "timeout": settings.nav_timeout_s * 1000,
    })


# record a trace load for the given page and URL, saving it to the specified trace file
async def trace_load(session: ClientSession, page: int, url: str, trace_file: Path) -> str:
    # one cold load: record from before navigation until the page has loaded
    await call_text(session, "performance_start_trace", {
        "pageId": page, "reload": False, "autoStop": False,
    })
    await navigate(session, page, url)
    return await call_text(session, "performance_stop_trace", {
        "pageId": page, "filePath": str(trace_file),
    })


async def record_trace(url: str, device: Device, run_dir: Path) -> dict[str, str]:
    async with open_page(device, run_dir) as (session, page):
        trace = await trace_load(session, page, url, trace_path(run_dir, device))

        set_id = first_match(INSIGHT_SET, trace, "insight set id")

        raw = {"trace": trace}
        for name in insight_names(trace):
            raw[f"insight:{name}"] = await call_text(session, "performance_analyze_insight", {
                "pageId": page, "insightSetId": set_id, "insightName": name,
            })
        raw["requests"] = await call_text(session, "list_network_requests", {
            "pageId": page, "resourceTypes": ["script", "stylesheet"],
        })
        raw["dom"] = await call_text(session, "evaluate_script", {
            "pageId": page, "function": "() => document.documentElement.outerHTML",
        })

    return raw
