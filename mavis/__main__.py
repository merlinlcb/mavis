"""Run the Mavis server: python -m mavis"""

from __future__ import annotations

import contextlib
import logging
import os

import uvicorn

from .runtime import Runtime
from .web import create_app


def main() -> None:
    logging.basicConfig(level=os.environ.get("MAVIS_LOG", "INFO"),
                        format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    rt = Runtime()
    app = create_app(rt)

    @contextlib.asynccontextmanager
    async def lifespan(_app):
        await rt.apply()
        yield
        await rt.stop()

    app.router.lifespan_context = lifespan
    uvicorn.run(app, host=os.environ.get("MAVIS_HOST", "0.0.0.0"),
                port=int(os.environ.get("MAVIS_PORT", "8700")), log_level="warning")


if __name__ == "__main__":
    main()
