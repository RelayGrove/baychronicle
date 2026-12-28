from decimal import Decimal
import unittest
from pathlib import Path

from baychronicle.service import Service, ServiceError, load_service


class FakeFleet:
    def __init__(self):
        self.calls = []

    def get(self, route):
        self.calls.append(route)
        page = len(self.calls)
        return {"response": [{"service_visit_id": "a"}],
                "pagination": {"next": page + 1}}


class Tests(unittest.TestCase):
    def test_demo_status_invoice_and_work(self):
        service = load_service(True, Path("/unused"))
        self.assertEqual(service.status()["result"]["appointment_state"], "unknown")
        detail = service.visit("demo-visit")["result"]
        self.assertEqual(detail["invoice"]["total"], "32.40")
        self.assertEqual(detail["work_items"][0]["pay_type"], "customer_pay")

    def test_history_bounds_and_deduplication(self):
        fleet = FakeFleet()
        result = Service(fleet, "alias", 2).history()["result"]
        self.assertFalse(result["complete"])
        self.assertEqual(result["visits"], [{"service_visit_id": "a"}])
        self.assertEqual(len(fleet.calls), 2)

    def test_refuses_a_path_as_a_visit_id_without_calling_provider(self):
        fleet = FakeFleet()
        with self.assertRaisesRegex(ServiceError, "invalid_visit_id"):
            Service(fleet, "alias", 2).visit("../wake_up")
        self.assertEqual(fleet.calls, [])


class ScriptedFleet:
    def __init__(self, *payloads):
        self.calls = []
        self.payloads = iter(payloads)

    def get(self, route):
        self.calls.append(route)
        return next(self.payloads)


class ProjectionTests(unittest.TestCase):
    def test_foreign_visit_stops_after_history(self):
        fleet = ScriptedFleet({"response": [], "pagination": {"next": None}})
        with self.assertRaisesRegex(ServiceError, "^visit_not_in_bounded_history$"):
            Service(fleet, "fixture", 1).visit("unlisted")
        self.assertEqual(fleet.calls, ["service_history?per_page=20&page=1"])

    def test_missing_cost_and_zero_cost_are_distinct(self):
        for cost, expected in [(None, None), ({"currency": "USD", "total": 0}, {"currency": "USD", "total": "0"})]:
            visit = {"service_visit_id": "a", "private": "ignored"}
            fleet = ScriptedFleet(
                {"response": {"visits": [visit], "pagination": {"next": None}}},
                {"response": {**visit, "cost": cost, "work_items": [{"internal": "ignored"}]}},
            )
            with self.subTest(cost=cost):
                result = Service(fleet, "fixture", 1).visit("a")["result"]
                self.assertEqual(result["invoice"], expected)
                self.assertNotIn("private", result)
                self.assertEqual(result["work_items"], [{}])

    def test_numeric_ids_are_lossless_and_deduplicated(self):
        number = 9007199254740993
        fleet = ScriptedFleet(
            {"response": [{"service_visit_id": number}], "pagination": {"next": 2}},
            {"response": {"visits": [{"service_visit_id": str(number)}], "pagination": {"next": None}}},
        )
        self.assertEqual(Service(fleet, "fixture", 2).history()["result"],
                         {"visits": [{"service_visit_id": str(number)}], "complete": True})

    def test_numeric_detail_still_requires_matching_history(self):
        for detail in (42, 43):
            fleet = ScriptedFleet(
                {"response": [{"service_visit_id": 42}], "pagination": {"next": None}},
                {"response": {"service_visit_id": detail}},
            )
            service = Service(fleet, "fixture", 1)
            if detail == 42:
                self.assertEqual(service.visit("42")["result"]["service_visit_id"], "42")
            else:
                with self.assertRaisesRegex(ServiceError, "invalid_provider_response"):
                    service.visit("42")
            self.assertEqual(fleet.calls[-1], "service_history/42")

    def test_invalid_ids_never_reach_detail_route(self):
        for value in (True, False, -1, 1.0, Decimal("1"), 10**128, None, "../private", {}):
            fleet = ScriptedFleet({"response": [{"service_visit_id": value}], "pagination": {"next": None}})
            with self.subTest(value=value), self.assertRaises(ServiceError) as error:
                Service(fleet, "fixture", 1).visit("1")
            self.assertEqual(error.exception.as_result(), {"schema_version": 1,
                             "error": "invalid_provider_response", "field": "service_visit_id"})
            self.assertEqual(len(fleet.calls), 1)

    def test_history_reports_only_schema_fields(self):
        for payload, field in [
            ({"response": {"private": "secret"}}, "visits"),
            ({"response": []}, "pagination"),
            ({"response": [], "pagination": {}}, "pagination.next"),
            ({"response": ["secret"], "pagination": {"next": None}}, "visit"),
        ]:
            with self.subTest(field=field), self.assertRaises(ServiceError) as error:
                Service(ScriptedFleet(payload), "fixture", 1).history()
            self.assertEqual(error.exception.as_result(), {"schema_version": 1,
                             "error": "invalid_provider_response", "field": field})

    def test_malformed_history_is_rejected(self):
        for payload in ({}, {"response": [], "pagination": {}},
                        {"response": [None], "pagination": {"next": None}},
                        {"response": [{}] * 21, "pagination": {"next": None}}):
            with self.subTest(payload=payload), self.assertRaisesRegex(ServiceError, "invalid_provider_response"):
                Service(ScriptedFleet(payload), "fixture", 1).history()

    def test_detail_id_mismatch_invalid_money_and_bad_work_items(self):
        for detail in ({"service_visit_id": "different"},
                       {"service_visit_id": "a", "cost": {"currency": "USD", "total": "NaN"}},
                       {"service_visit_id": "a", "work_items": [None]}):
            fleet = ScriptedFleet(
                {"response": [{"service_visit_id": "a"}], "pagination": {"next": None}},
                {"response": detail},
            )
            with self.subTest(detail=detail), self.assertRaisesRegex(ServiceError, "invalid_provider_response"):
                Service(fleet, "fixture", 1).visit("a")


    def test_cached_vehicle_projects_only_selected_fields_and_keeps_timestamps(self):
        fleet = ScriptedFleet({"response": {
            "vin": "not-for-output",
            "drive_state": {"latitude": 12.345},
            "charge_state": {"battery_level": 0, "battery_range": Decimal("10.5"), "timestamp": 1700000000000,
                             "charge_port_door_open": True, "charging_state": "Disconnected"},
            "climate_state": {"inside_temp": Decimal("NaN"), "outside_temp": 0,
                              "is_climate_on": False, "timestamp": True},
            "vehicle_state": {"odometer": 1234.5, "car_version": "2026.1", "timestamp": 1700000001000,
                              "vehicle_name": "private name"},
        }})
        result = Service(fleet, "fixture", 1).vehicle()["result"]
        self.assertEqual(fleet.calls, ["vehicle_data_cached"])
        self.assertEqual(result, {"freshness": "cached", "data": {
            "charge_state": {"timestamp_ms": 1700000000000, "battery_level": 0,
                             "battery_range": 10.5, "charging_state": "Disconnected"},
            "climate_state": {"timestamp_ms": None, "outside_temp": 0, "is_climate_on": False},
            "vehicle_state": {"timestamp_ms": 1700000001000, "odometer": 1234.5, "car_version": "2026.1"},
        }})

    def test_invalid_cached_vehicle_response_is_rejected(self):
        for payload in ({}, {"response": []}):
            with self.subTest(payload=payload), self.assertRaisesRegex(ServiceError, "invalid_provider_response"):
                Service(ScriptedFleet(payload), "fixture", 1).vehicle()


    def test_release_notes_keep_versions_and_bound_items_and_text(self):
        release = {
            "title": "Example", "description": "x" * 3200, "customer_version": "2026.1",
            "image_url": "https://example.test/image", "is_fallback": False,
        }
        fleet = ScriptedFleet({"response": {
            "deployed_version": "2026.1", "staged_version": None,
            "release_notes_version": "2026.1", "release_notes": [release] * 51,
        }})
        output = Service(fleet, "fixture", 1).release_notes()["result"]
        self.assertEqual(fleet.calls, ["release_notes"])
        self.assertEqual(output["deployed_version"], "2026.1")
        self.assertIsNone(output["staged_version"])
        self.assertTrue(output["truncated"])
        self.assertEqual(len(output["release_notes"]), 50)
        first = output["release_notes"][0]
        self.assertEqual(len(first["description"]), 2400)
        self.assertFalse(first["is_fallback"])
        self.assertNotIn("image_url", first)

    def test_alert_projection_preserves_provider_order_without_extra_fields(self):
        first = {"name": "DEMO_first", "time": "2026-01-02T15:05:00Z",
                 "audiences": ["customer", 5, "service"], "user_text": "Fixture alert",
                 "vin": "hidden", "internal": "hidden"}
        second = {"name": "DEMO_second", "user_text": "Another alert"}
        fleet = ScriptedFleet({"response": {"recent_alerts": [first, second]}})
        output = Service(fleet, "fixture", 1).recent_alerts()["result"]
        self.assertEqual(fleet.calls, ["recent_alerts"])
        self.assertEqual(output["recent_alerts"], [
            {"name": "DEMO_first", "time": "2026-01-02T15:05:00Z",
             "audiences": ["customer", "service"], "user_text": "Fixture alert"},
            second,
        ])
        self.assertFalse(output["truncated"])

    def test_empty_endpoint_lists_and_invalid_envelopes(self):
        for endpoint in ("release_notes", "recent_alerts"):
            with self.subTest(endpoint=endpoint):
                empty = Service(ScriptedFleet({"response": {endpoint: []}}), "fixture", 1)
                self.assertEqual(getattr(empty, endpoint)()["result"][endpoint], [])
                for payload in ({"response": []}, {"response": {}}, {"response": {endpoint: [None]}}):
                    service = Service(ScriptedFleet(payload), "fixture", 1)
                    with self.assertRaisesRegex(ServiceError, "invalid_provider_response"):
                        getattr(service, endpoint)()
