import httpx

from wpi.config import settings

PSI = "https://www.googleapis.com/pagespeedonline/v5/runPagespeed"
CATEGORIES = ["PERFORMANCE", "ACCESSIBILITY", "BEST_PRACTICES", "SEO", "AGENTIC_BROWSING"]


async def fetch_psi(url: str, strategy: str) -> dict:
    # a list value repeats the key: one call, one result with every category
    params = {"url": url, "strategy": strategy,
              "category": CATEGORIES, "key": settings.psi_api_key}

    async with httpx.AsyncClient(timeout=90) as client:
        res = await client.get(PSI, params=params)
        res.raise_for_status()
        return res.json()
