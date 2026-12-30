"""The site, as deployed: one process, real connections. Started by the load test."""

import os

import uvicorn

from app.main import create_app
from tests.load.settings import load_settings, pretend

if __name__ == "__main__":
    pretend()
    settings = load_settings(worker_in_api=os.environ["LOAD_WORKER"] == "in-api")
    port = int(os.environ["LOAD_PORT"])
    app = create_app(settings)
    uvicorn.run(app, host="127.0.0.1", port=port, access_log=False, log_level="warning")
