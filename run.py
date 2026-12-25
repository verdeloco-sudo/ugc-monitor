"""Entry point: ``python run.py`` serves the monitor on 0.0.0.0:$PORT (8000)."""

import os

import uvicorn

if __name__ == "__main__":
    uvicorn.run(
        "src.api.app:app",
        host=os.environ.get("HOST", "0.0.0.0"),
        port=int(os.environ.get("PORT", "8000")),
        reload=False,
    )
