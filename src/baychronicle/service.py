"""Bounded, read-only Fleet service requests and common response projection."""
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
from hashlib import sha256
import json
from pathlib import Path
import re
from urllib.request import Request, build_opener
from uuid import uuid4

from .oauth import FileToken, RefreshToken
from .state import DEFAULT_ACCOUNT_LIMIT, DEFAULT_CALLER_LIMIT, LocalState
from .transport import NoRedirect, ServiceError, read_private, request_json


BASE_URL = "https://fleet-api.prd.na.vn.cloud.tesla.com"
VISIT_ID = re.compile(r"[A-Za-z0-9_-]{1,128}")
VIN = re.compile(r"[A-HJ-NPR-Z0-9]{17}")
DEFAULT_CONFIG = Path.home() / ".config/baychronicle/config.json"


FLEET_ROUTE = re.compile(
    r"service_data|vehicle_data_cached|release_notes|recent_alerts"
    r"|service_history(?:\?per_page=20&page=[1-5]|/[A-Za-z0-9_-]{1,128})"
)
MAX_FLEET_ITEMS = 50
FLEET_ERRORS = {401: "authorization_unavailable", 403: "access_denied",
                404: "not_found", 429: "rate_limited"}
CACHE_ERRORS = {**FLEET_ERRORS, 404: "cached_data_unavailable", 412: "unsupported_vehicle"}


class Fleet:
    def __init__(self, vin: str, tokens: FileToken | RefreshToken,
                 state: LocalState | None = None, caller: str = "cli"):
        if not VIN.fullmatch(vin):
            raise ServiceError("invalid_configuration")
        self.vin = vin
        self.tokens = tokens
        self.state = state
        self.caller = caller
        self.opener = build_opener(NoRedirect())

    def get(self, route: str) -> dict:
        if not FLEET_ROUTE.fullmatch(route):
            raise ServiceError("unsupported_fleet_route")
        token = self.tokens.access()
        try:
            return self._get_with_token(route, token)
        except ServiceError as error:
            if str(error) != "authorization_unavailable" or not isinstance(self.tokens, RefreshToken):
                raise
        return self._get_with_token(route, self.tokens.access(rejected=token))

    def _get_with_token(self, route: str, token: str) -> dict:
        request = Request(f"{BASE_URL}/api/1/vehicles/{self.vin}/{route}",
                          headers={"Authorization": f"Bearer {token}", "Accept": "application/json"},
                          method="GET")
        errors = CACHE_ERRORS if route == "vehicle_data_cached" else FLEET_ERRORS
        if self.state is None:
            return request_json(self.opener, request, errors)
        operation = "service_visit" if route.startswith("service_history/") else route.split("?", 1)[0]
        request_id = self.state.reserve(self.caller, operation)
        try:
            result = request_json(self.opener, request, errors)
        except ServiceError as error:
            self.state.finish(request_id, str(error))
            raise
        self.state.finish(request_id, "ok")
        return result


class Demo:
    def get(self, route: str):
        visit = {"service_visit_id": "demo-visit", "status": "delivered", "visit_type": "mobile",
                 "completed_at": "2026-01-02T15:05:00Z"}
        if route == "service_data":
            return {"response": {"demo": True}}
        if route == "vehicle_data_cached":
            return {"response": {
                "charge_state": {"battery_level": 72, "battery_range": 218.5,
                                 "charging_state": "Disconnected", "timestamp": 1767366300000},
                "vehicle_state": {"car_version": "2026.1", "odometer": 1234.5,
                                  "timestamp": 1767366300000},
            }}
        if route == "release_notes":
            return {"response": {
                "deployed_version": "2026.1", "staged_version": None, "release_notes_version": "2026.1",
                "release_notes": [{"title": "Example update", "description": "Synthetic release note.",
                                   "customer_version": "2026.1", "show_in_history": True}],
            }}
        if route == "recent_alerts":
            return {"response": {"recent_alerts": [
                {"name": "DEMO_alert", "time": "2026-01-02T15:05:00Z",
                 "audiences": ["customer"], "user_text": "Example vehicle alert."},
            ]}}
        if route == "service_history/demo-visit":
            return {"response": {**visit, "work_items": [{"description": "Example tire rotation",
                      "correction_code": "DEMO", "pay_type": "customer_pay"}],
                      "cost": {"currency": "USD", "total": "32.40"}}}
        return {"response": [visit], "pagination": {"next": None}}


def visit_summary(value: dict) -> dict:
    if not isinstance(value, dict):
        raise ServiceError("invalid_provider_response", field="visit")
    visit_id = value.get("service_visit_id")
    # Preserve exact decimal IDs across JSON clients, including JavaScript.
    if type(visit_id) is int and 0 <= visit_id < 10**128:
        visit_id = str(visit_id)
    if not isinstance(visit_id, str) or not VISIT_ID.fullmatch(visit_id):
        raise ServiceError("invalid_provider_response", field="service_visit_id")
    result = {"service_visit_id": visit_id}
    for key in ("status", "visit_type", "completed_at"):
        item = value.get(key)
        if isinstance(item, str):
            result[key] = item[:80]
    return result


def invoice(value):
    if value is None:
        return None
    if not isinstance(value, dict) or not isinstance(value.get("currency"), str):
        raise ServiceError("invalid_provider_response")
    output = {"currency": value["currency"][:8]}
    for key in ("subtotal", "tax", "total", "paid", "due"):
        amount = value.get(key)
        if amount is None:
            continue
        try:
            number = Decimal(str(amount))
            if not number.is_finite() or not -15 <= number.adjusted() <= 15:
                raise InvalidOperation
        except InvalidOperation:
            raise ServiceError("invalid_provider_response") from None
        output[key] = str(number)
    return output


CACHE_FIELDS = {
    "charge_state": {
        "battery_level": "number", "usable_battery_level": "number",
        "battery_range": "number", "charge_limit_soc": "number", "charging_state": "text",
    },
    "climate_state": {"inside_temp": "number", "outside_temp": "number", "is_climate_on": "bool"},
    "vehicle_state": {"odometer": "number", "car_version": "text"},
}


def cached_block(raw: dict, fields: dict[str, str]) -> dict:
    timestamp = raw.get("timestamp")
    result = {"timestamp_ms": timestamp if type(timestamp) is int and timestamp > 0 else None}
    for key, kind in fields.items():
        value = raw.get(key)
        if kind == "text" and isinstance(value, str):
            result[key] = value[:100]
        elif kind == "bool" and type(value) is bool:
            result[key] = value
        elif kind == "number" and type(value) in (int, float, Decimal):
            if isinstance(value, Decimal) and not value.is_finite():
                continue
            if -10**12 <= value <= 10**12:
                result[key] = value if type(value) is int else float(value)
    return result


class Service:
    def __init__(self, transport, alias: str, max_pages: int, demo: bool = False,
                 state: LocalState | None = None, vehicle_key: str | None = None):
        self.transport = transport
        self.alias = alias
        self.max_pages = max_pages
        self.demo = demo
        self.state = state
        self.vehicle_key = vehicle_key

    def result(self, operation: str, data: dict) -> dict:
        return {"schema_version": 1, "operation": operation, "vehicle_alias": self.alias,
                "source": "demo" if self.demo else "tesla_fleet_api",
                "fetched_at": datetime.now(timezone.utc).isoformat(), "receipt": uuid4().hex,
                "result": data}

    def status(self) -> dict:
        response = self.transport.get("service_data")
        if "response" not in response:
            raise ServiceError("invalid_provider_response")
        return self.result("status", {"appointment_state": "unknown",
                           "reason": "provider_semantics_unverified"})

    def vehicle(self) -> dict:
        raw = self.transport.get("vehicle_data_cached").get("response")
        if not isinstance(raw, dict):
            raise ServiceError("invalid_provider_response")
        blocks = {
            name: cached_block(raw[name], fields)
            for name, fields in CACHE_FIELDS.items() if isinstance(raw.get(name), dict)
        }
        return self.result("vehicle", {"freshness": "cached", "data": blocks})

    def fleet_items(self, route: str) -> tuple[dict, list[dict]]:
        response = self.transport.get(route).get("response")
        if not isinstance(response, dict):
            raise ServiceError("invalid_provider_response")
        items = response.get(route)
        if not isinstance(items, list) or any(not isinstance(item, dict) for item in items):
            raise ServiceError("invalid_provider_response")
        return response, items

    def release_notes(self) -> dict:
        source, items = self.fleet_items("release_notes")
        versions = {
            key: source[key][:100] if isinstance(source[key], str) else None
            for key in ("deployed_version", "staged_version", "release_notes_version") if key in source
        }
        notes = []
        for item in items[:MAX_FLEET_ITEMS]:
            note = {key: item[key][:limit] for key, limit in (
                ("title", 200), ("description", 2400), ("customer_version", 100),
            ) if isinstance(item.get(key), str)}
            note.update({key: item[key] for key in ("show_in_history", "is_fallback")
                         if isinstance(item.get(key), bool)})
            notes.append(note)
        return self.result("release_notes", {
            **versions, "release_notes": notes, "truncated": len(items) > MAX_FLEET_ITEMS,
        })

    def recent_alerts(self, compare: bool = False) -> dict:
        _, items = self.fleet_items("recent_alerts")
        alerts = []
        for item in items[:MAX_FLEET_ITEMS]:
            alert = {key: item[key][:limit] for key, limit in (
                ("name", 160), ("time", 80), ("user_text", 600),
            ) if isinstance(item.get(key), str)}
            audiences = item.get("audiences")
            if isinstance(audiences, list):
                alert["audiences"] = [value[:80] for value in audiences[:10] if isinstance(value, str)]
            alerts.append(alert)
        truncated = len(items) > MAX_FLEET_ITEMS
        data = {"recent_alerts": alerts, "truncated": truncated}
        result = self.result("recent_alerts", data)
        if compare:
            if self.demo:
                data["comparison"] = {"status": "demo_no_baseline", "newly_observed": None}
            elif self.state is not None and self.vehicle_key is not None:
                data["comparison"] = self.state.compare_alerts(
                    self.vehicle_key, result["fetched_at"], truncated, alerts,
                )
            else:
                raise ServiceError("local_state_unavailable")
        return result

    def usage(self) -> dict:
        if self.state is None:
            raise ServiceError("local_state_unavailable")
        return {"schema_version": 1, "operation": "usage", **self.state.usage()}

    def history(self) -> dict:
        entries = {}
        for page in range(1, self.max_pages + 1):
            payload = self.transport.get(f"service_history?per_page=20&page={page}")
            rows = payload.get("response")
            pagination = payload.get("pagination")
            if isinstance(rows, dict):
                pagination = rows.get("pagination", pagination)
                rows = rows.get("visits")
            if not isinstance(rows, list) or len(rows) > 20:
                raise ServiceError("invalid_provider_response", field="visits")
            if not isinstance(pagination, dict):
                raise ServiceError("invalid_provider_response", field="pagination")
            if "next" not in pagination:
                raise ServiceError("invalid_provider_response", field="pagination.next")
            for row in rows:
                visit = visit_summary(row)
                entries.setdefault(visit["service_visit_id"], visit)
            if pagination["next"] is None:
                return self.result("history", {"visits": list(entries.values()), "complete": True})
        return self.result("history", {"visits": list(entries.values()), "complete": False})

    def visit(self, visit_id: str) -> dict:
        if not isinstance(visit_id, str) or not VISIT_ID.fullmatch(visit_id):
            raise ServiceError("invalid_visit_id")
        visits = self.history()["result"]["visits"]
        if visit_id not in {visit["service_visit_id"] for visit in visits}:
            raise ServiceError("visit_not_in_bounded_history")
        value = self.transport.get(f"service_history/{visit_id}").get("response")
        summary = visit_summary(value)
        if summary["service_visit_id"] != visit_id:
            raise ServiceError("invalid_provider_response", field="service_visit_id")
        items = value.get("work_items", [])
        if not isinstance(items, list) or any(not isinstance(item, dict) for item in items):
            raise ServiceError("invalid_provider_response")
        work_items = [{key: item[key][:500] for key in ("correction_code", "description", "pay_type")
                       if isinstance(item.get(key), str)} for item in items[:100]]
        return self.result("visit", {**summary, "work_items": work_items,
                           "work_items_truncated": len(items) > 100,
                           "invoice": invoice(value.get("cost"))})


def load_service(demo: bool, config_path: Path, caller: str = "cli") -> Service:
    if demo:
        return Service(Demo(), "demo-vehicle", 1, demo=True)
    try:
        config = json.loads(read_private(config_path))
        vin = config["vin"]
        alias, max_pages = config["vehicle_alias"], config.get("max_pages", 2)
        if (not VIN.fullmatch(vin) or not isinstance(alias, str)
                or not 0 < len(alias) <= 64 or type(max_pages) is not int or not 1 <= max_pages <= 5):
            raise ValueError
        limits = config.get("request_limits", {})
        if not isinstance(limits, dict):
            raise ValueError
        caller_limit = limits.get("caller_per_utc_day", DEFAULT_CALLER_LIMIT)
        account_limit = limits.get("account_per_utc_day", DEFAULT_ACCOUNT_LIMIT)
        if (type(caller_limit) is not int or type(account_limit) is not int
                or not 1 <= caller_limit <= account_limit <= 10000):
            raise ValueError
        if "oauth" in config:
            if "access_token_path" in config:
                raise ValueError
            oauth = config["oauth"]
            token_path = Path(oauth["token_path"])
            client_id = oauth["client_id"]
            if not isinstance(client_id, str) or not client_id.strip() or len(client_id) > 512:
                raise ValueError
            tokens = RefreshToken(token_path, client_id)
        else:
            token_path = Path(config["access_token_path"])
            tokens = FileToken(token_path)
        if not token_path.is_absolute():
            raise ValueError
    except (ValueError, KeyError, TypeError, RecursionError):
        raise ServiceError("invalid_configuration") from None
    state = LocalState(config_path.absolute().parent / "local-state", caller_limit, account_limit)
    return Service(Fleet(vin, tokens, state, caller), alias, max_pages, state=state,
                   vehicle_key=sha256(vin.encode()).hexdigest())
