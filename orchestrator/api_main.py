import os

os.environ.setdefault("ORCHESTRATOR_ROLE", "api")

from core.app_factory import create_orchestrator_app

app = create_orchestrator_app(include_monitor=False)

if __name__ == "__main__":
    import uvicorn

    port = int(os.environ.get("PORT", "8000"))
    uvicorn.run("api_main:app", host="0.0.0.0", port=port)
