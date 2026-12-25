"""Run Playwright against disposable account storage."""
if __name__ == "__main__":
    import sys
    import tempfile
    from pathlib import Path
    import uvicorn
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    from backend import api, auth

    auth.ROOT.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(dir=auth.ROOT) as tmp:
        auth.ROOT = Path(tmp)
        uvicorn.run(api.app, host="127.0.0.1", port=int(sys.argv[1]))
