from fastapi import HTTPException
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

from .api import BASE_DIR, app

frontend = BASE_DIR / "frontend" / "dist"
app.mount("/assets", StaticFiles(directory=frontend / "assets"), name="assets")


@app.get("/{path:path}", include_in_schema=False)
async def serve_frontend(path: str):
    if path.split("/", 1)[0] in {"api", "ws"}:
        raise HTTPException(status_code=404)

    candidate = (frontend / path).resolve()
    if candidate.is_relative_to(frontend) and candidate.is_file():
        return FileResponse(candidate)
    return FileResponse(frontend / "index.html")
