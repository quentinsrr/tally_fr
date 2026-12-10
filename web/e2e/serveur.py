"""API server for the browser tests: offline demo model (slowed down), two copies of the Lumora demo database.

Started by playwright.config.ts. It needs the test PostgreSQL of the Python tests (TEST_DATABASE_URL, already seeded
by ``pytest``); everything it writes goes to a fresh instance directory.

    TEST_DATABASE_URL=postgresql://tally:tally@127.0.0.1:55460/tally_test python web/e2e/serveur.py 8100 3100
"""

from __future__ import annotations

import datetime as dt
import os
import shutil
import sys
from pathlib import Path
from urllib.parse import urlsplit

import uvicorn
from fastapi.testclient import TestClient

from tally.api.app import create_app
from tally.config import Settings
from tally.workspace.registry import Workspace

ROOT = Path(__file__).resolve().parents[2]
LUMORA = ROOT / "examples" / "lumora"
INSTANCE = ROOT / "web" / ".e2e" / "instance"
USER, PASSWORD = "e2e", "mot-de-passe-des-tests"


def main(api_port: int, web_port: int) -> None:
    """Prepare a fresh instance (account, two databases), then serve the API.

    Args:
        api_port: Port of the API.
        web_port: Port of the web app (allowed by CORS).
    """
    url = os.environ["TEST_DATABASE_URL"]
    shutil.rmtree(INSTANCE, ignore_errors=True)
    settings = Settings(
        database_url=url,
        llm_provider="fake",
        fake_delay_seconds=float(os.environ.get("E2E_MODEL_DELAY", "2")),
        llm_ledger=None,
        trace_dir=None,
        llm_cache=False,
        semantic_layer_file=LUMORA / "semantic_layer.yaml",
        benchmark_file=LUMORA / "benchmark.yaml",
        results_dir=LUMORA / "results",
        seed_demo=False,
        today=dt.date(2026, 10, 1),
        instance_dir=INSTANCE,
        cors_origins=[f"http://127.0.0.1:{web_port}", f"http://localhost:{web_port}"],
        log_level="WARNING",
    )
    workspace = Workspace(settings)
    workspace.accounts.create(USER, PASSWORD, "admin")
    target = urlsplit(url)
    layer = (LUMORA / "semantic_layer.yaml").read_text(encoding="utf-8")
    with TestClient(create_app(settings=settings, workspace=workspace)) as client:
        client.post("/api/auth/login", json={"username": USER, "password": PASSWORD})
        for cid, name in (("lumora-a", "Lumora A"), ("lumora-b", "Lumora B")):
            form = {"id": cid, "name": name, "dialect": "postgres", "host": target.hostname, "port": target.port,
                    "database": target.path.strip("/"), "username": "tally_reader", "password": "tally_reader",
                    "data_schema": "public"}  # fmt: skip
            assert client.post("/api/connections", json=form).status_code == 201, cid
            assert client.put(f"/api/connections/{cid}/layer", json={"yaml": layer}).json()["saved"], cid
    app = create_app(settings=settings, workspace=workspace)
    uvicorn.run(app, host="127.0.0.1", port=api_port, log_level="warning")


if __name__ == "__main__":
    main(int(sys.argv[1]), int(sys.argv[2]))
