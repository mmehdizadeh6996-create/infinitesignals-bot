import sys
import types

try:
    import aiohttp  # noqa: F401
except ImportError:  # the logic under test never touches the network
    stub = types.ModuleType("aiohttp")
    stub.ClientTimeout = lambda **k: None

    class _Session:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *a):
            pass

    stub.ClientSession = _Session
    sys.modules["aiohttp"] = stub

try:
    import asyncpg  # noqa: F401
except ImportError:
    stub = types.ModuleType("asyncpg")
    stub.Pool = object
    stub.UniqueViolationError = type("UniqueViolationError", (Exception,), {})
    sys.modules["asyncpg"] = stub
