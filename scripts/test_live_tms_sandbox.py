import asyncio
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from backend.config import Settings
from backend.tms.client import TMSClient


async def main() -> None:
    settings = Settings()
    async with TMSClient(settings) as client:
        # 1. Fetch 1 page of NDRs
        page = await anext(client.ndr_pages(status="open"), [])
        print("NDRs fetched:", len(page))
        if page:
            print("First event:", page[1])

        # 2. Check valid & invalid pincodes
        valid = await client.is_serviceable("560038")
        print("560038 ->", valid)
        try:
            invalid = await client.is_serviceable("56003")
            print("56003  ->", invalid)
        except ValueError as exc:
            print("56003  -> ValueError:", exc)


if __name__ == "__main__":
    asyncio.run(main())
