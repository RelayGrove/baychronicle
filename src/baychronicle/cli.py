"""Command line entry point for the shared BayChronicle response schema."""
import argparse
import json
from pathlib import Path
import sys

from .catalog import capabilities
from .service import DEFAULT_CONFIG, ServiceError, load_service


def parser(prog: str) -> argparse.ArgumentParser:
    result = argparse.ArgumentParser(prog=prog)
    result.add_argument("--demo", action="store_true", help="Use synthetic records")
    result.add_argument("--config", type=Path, default=DEFAULT_CONFIG)
    return result


def main():
    arguments = parser("baychronicle")
    commands = arguments.add_subparsers(dest="operation", required=True)
    commands.add_parser("status")
    commands.add_parser("history")
    commands.add_parser("vehicle", help="Read cached vehicle data without waking the car")
    commands.add_parser("release-notes", help="Read firmware release notes")
    alerts = commands.add_parser("recent-alerts", help="Read recent vehicle alerts")
    alerts.add_argument("--compare", action="store_true", help="Compare with and update the local alert baseline")
    commands.add_parser("usage", help="Read today's local Fleet API request counts without calling Tesla")
    catalog = commands.add_parser("capabilities", help="List CLI operations and Fleet API groups")
    catalog.add_argument("--all", action="store_true", help="Include all documented endpoint paths")
    visit = commands.add_parser("visit")
    visit.add_argument("service_visit_id")
    args = arguments.parse_args()
    if args.operation == "capabilities":
        print(json.dumps(capabilities(args.all)))
        return 0
    try:
        service = load_service(args.demo, args.config)
        if args.operation == "visit":
            result = service.visit(args.service_visit_id)
        elif args.operation == "recent-alerts":
            result = service.recent_alerts(args.compare)
        else:
            result = getattr(service, args.operation.replace("-", "_"))()
        print(json.dumps(result))
    except ServiceError as error:
        print(json.dumps(error.as_result()), file=sys.stderr)
        return 1
    return 0
