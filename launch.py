"""Select fixture or configured discovery before reading any machine config."""

import json
import os
import time
from pathlib import Path

import server


class DemoService:
    def __init__(self, machines):
        self.machines = {item["id"]: item for item in machines}

    def public_machines(self):
        return [
            {"id": m["id"], "label": m["label"], "color": m["color"], "via": "demo"}
            for m in self.machines.values()
        ]

    def get_services(self, machine_id):
        machine = self.machines.get(machine_id)
        if machine is None:
            return None
        containers = machine["containers"]
        return {
            "ok": True,
            "online": True,
            "ts": time.time(),
            "machine": {"id": machine_id, "label": machine["label"]},
            "host_stats": machine["host_stats"],
            "containers": containers,
            "apps": server.group_containers_by_compose(containers),
        }

    def get_container_detail(self, machine_id, name):
        machine = self.machines.get(machine_id)
        if machine is None:
            return 404, {"ok": False, "error": "unknown machine"}
        for container in machine["containers"]:
            if container["name"] == name:
                return 200, {**container, "ok": True, "ts": time.time()}
        return 404, {"ok": False, "error": "container not found"}

    def get_constellation(self):
        return {"deps": [], "labels": {}}


def main():
    mode = os.getenv("GALAXY_DEMO", "0")
    if mode == "0":
        return server.main()
    if mode != "1":
        raise SystemExit("GALAXY_DEMO must be 0 or 1")

    path = Path(__file__).parent / "demo" / "demo-data.json"
    data = json.loads(path.read_text(encoding="utf-8"))
    service = DemoService(data["machines"])
    host = os.getenv("GALAXY_HOST", server.DEFAULT_HOST)
    port = int(os.getenv("GALAXY_PORT", server.DEFAULT_PORT))
    with server.ReusableThreadingHTTPServer((host, port), server.make_handler(service)) as http:
        print(f"Galaxy demo listening on port {http.server_port}", flush=True)
        try:
            http.serve_forever()
        except KeyboardInterrupt:
            pass
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
