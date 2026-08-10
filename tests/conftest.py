import pytest_asyncio

from saga.config import Settings
from saga.db import apply_schema, create_pool, seed


@pytest_asyncio.fixture
async def pool():
    p = await create_pool(Settings(_env_file=None))
    await apply_schema(p)
    await seed(p, 1_000_000, 1000)
    yield p
    await p.close()
