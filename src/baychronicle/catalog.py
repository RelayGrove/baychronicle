"""Offline inventory of documented Fleet API endpoints and supported operations."""
from importlib.resources import files
import json


VEHICLE_PATH = "/api/1/vehicles/{vin}/"
OPERATIONS = {
    "status": "service_data",
    "history": "service_history",
    "visit": "service_history/{service_visit_id}",
    "vehicle": "vehicle_data_cached",
    "release-notes": "release_notes",
    "recent-alerts": "recent_alerts",
}


def capabilities(include_routes: bool = False) -> dict:
    inventory = json.loads(files("baychronicle").joinpath("fleet_api_inventory.json").read_text())
    groups = inventory["groups"]
    implemented = {VEHICLE_PATH + route: operation for operation, route in OPERATIONS.items()}
    catalog = {}
    for name, group in groups.items():
        endpoints = group["endpoints"]
        summary = {
            "reference": group["reference"],
            "documented_routes": len(endpoints),
            "get_routes": sum(endpoint["method"] == "GET" for endpoint in endpoints),
        }
        if include_routes:
            summary["endpoints"] = [
                {**endpoint, "operation": implemented.get(endpoint["path"])
                 if endpoint["method"] == "GET" else None}
                for endpoint in endpoints
            ]
        catalog[name] = summary
    return {
        "schema_version": 1,
        "operation": "capabilities",
        "inventory_reviewed_on": inventory["reviewed_on"],
        "operations": [
            {"cli": "capabilities", "mcp": "fleet_capabilities", "fleet_route": None},
            *({"cli": operation, "mcp": "service_" + operation.replace("-", "_"), "fleet_route": VEHICLE_PATH + route}
              for operation, route in OPERATIONS.items()),
        ],
        "groups": catalog,
    }
