"""A fake OpenAI-compatible server for trying the UI without a GPU.

    python scripts/fake_llm_server.py   # listens on 127.0.0.1:8080

Replies are canned; it only exists to exercise the app end to end.
"""

import sys
from pathlib import Path

import httpx
import uvicorn
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import Response
from starlette.routing import Route

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from tests.conftest import fake_llm_handler  # noqa: E402


async def handle(request: Request):
    body = await request.body()
    r = fake_llm_handler(httpx.Request(request.method, str(request.url), content=body))
    return Response(r.content, status_code=r.status_code, headers={"content-type": r.headers.get("content-type", "application/json")})


app = Starlette(routes=[Route("/v1/{path:path}", handle, methods=["GET", "POST"])])

if __name__ == "__main__":
    uvicorn.run(app, host="127.0.0.1", port=int(sys.argv[1]) if len(sys.argv) > 1 else 8080)
