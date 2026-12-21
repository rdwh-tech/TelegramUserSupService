"""Check the Mini App proxy image configuration or an already running stack."""

import argparse
import json
from pathlib import Path
import re
import subprocess
from urllib.error import HTTPError
from urllib.request import urlopen


ROOT = Path(__file__).resolve().parents[2]
COMPANY = "a0b1c2d3-0123-4567-89ab-cdef01234567"
TICKET = "00000004-0000-4000-8000-000000000002"


def check_compose():
    result = subprocess.run(
        ["docker", "compose", "--env-file", ".env.example", "config", "--format", "json"],
        cwd=ROOT, check=True, capture_output=True, text=True,
    )
    proxy = json.loads(result.stdout)["services"]["proxy"]
    assert "build" in proxy, "Proxy must build the Mini App assets into its image"
    assert Path(proxy["build"]["context"]).resolve() == ROOT / "miniapp"
    assert proxy["ports"][0]["target"] == 8080
    assert proxy["ports"][0]["host_ip"] == "127.0.0.1"
    print("Passed: proxy builds the Mini App and retains the local published port")


def check_routes(origin):
    def get(path):
        try:
            with urlopen(origin.rstrip("/") + path, timeout=10) as response:
                return response.status, response.headers.get_content_type(), response.read()
        except HTTPError as error:
            return error.code, error.headers.get_content_type(), error.read()

    status, content_type, index = get("/mini/")
    assert status == 200 and content_type == "text/html", "Mini App index is unavailable"
    assert b'id="root"' in index and b"telegram-web-app.js" in index
    assert get(f"/mini/{COMPANY}?ticket={TICKET}") == (200, "text/html", index)
    assets = re.findall(rb'(?:src|href)="(/mini/assets/[^\"]+)"', index)
    assert assets, "Mini App index must reference its compiled assets"
    for asset in assets:
        path = asset.decode()
        status, content_type, content = get(path)
        assert status == 200 and content and content_type != "text/html", path
        if path.endswith(".js"):
            assert content_type in ("application/javascript", "text/javascript"), path
        elif path.endswith(".css"):
            assert content_type == "text/css", path
    assert get("/mini/assets/missing.js")[0] == 404
    assert get("/login")[0] == 200 and get("/login")[2] != index
    assert get("/health")[0] == 200
    assert get("/api/miniapp/v1/home")[0] == 401
    assert get("/internal/bot/v1/config")[0] == 404
    print("Passed: Mini App index, deep link, compiled assets, API and panel routing")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--url", help="Base URL of a running Compose stack")
    args = parser.parse_args()
    if args.url:
        check_routes(args.url)
    else:
        check_compose()
