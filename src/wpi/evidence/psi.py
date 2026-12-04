import httpx

from wpi.config import settings

PSI = "https://www.googleapis.com/pagespeedonline/v5/runPagespeed"


async def fetch_psi(url: str, strategy: str) -> dict:
    params = {"url": url, "strategy": strategy,
              "category": "performance",  "key": settings.psi_api_key}

    async with httpx.AsyncClient(timeout=90) as client:
        res = await client.get(PSI, params=params)
        res.raise_for_status()
        return res.json()
