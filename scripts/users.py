"""Manage Deephold users (D-043) through the API's `/internal/users` routes.

    python scripts/users.py list
    python scripts/users.py add <user_id> [--reader]      # new user, or approve a waiting one
    python scripts/users.py restore <user_id>             # give a removed user access again
    python scripts/users.py role <user_id> reader|writer
    python scripts/users.py remove <user_id>              # soft: their files are kept

Needs DEEPHOLD_API_URL (e.g. https://deephold-api-dev.onrender.com) and INTERNAL_API_TOKEN in
the environment. Standard library only. The token is never printed.
"""

import argparse
import json
import os
import re
import sys
import urllib.error
import urllib.request
from typing import Any

USER_ID = re.compile(r"^user_[0-9A-Za-z]{10,40}$")
TIMEOUT_S = 150  # the API may be waking from sleep on Render's free plan


def call(method: str, path: str, body: dict[str, Any] | None = None) -> Any:
    base = os.environ.get("DEEPHOLD_API_URL", "").rstrip("/")
    token = os.environ.get("INTERNAL_API_TOKEN", "")
    if not base.startswith("https://") and not base.startswith("http://localhost"):
        sys.exit("set DEEPHOLD_API_URL to the API's https URL")
    if not token:
        sys.exit("set INTERNAL_API_TOKEN")
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(  # noqa: S310 - scheme checked above
        f"{base}/internal/users{path}",
        data=data,
        method=method,
        headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"},
    )
    try:
        with urllib.request.urlopen(req, timeout=TIMEOUT_S) as resp:  # noqa: S310
            return json.load(resp)
    except urllib.error.HTTPError as exc:
        try:
            detail = json.load(exc).get("error") or exc.reason
        except (ValueError, AttributeError):
            detail = exc.reason
        sys.exit(f"error {exc.code}: {detail}")


def mask(email: str | None) -> str:
    """`ab***@example.com`: enough to recognise someone, not to collect addresses from logs."""
    if not email or "@" not in email:
        return ""
    name, _, domain = email.partition("@")
    return f"{name[:2]}***@{domain}"


def show_list(result: dict[str, Any], emails: bool) -> None:
    s = result["seats"]
    print(
        f"active {s['active']}/{s['max_users']} · waiting {s['waiting']} · removed {s['removed']}"
        f" · automatic admissions used {s['auto_admitted']}/{s['auto_admit_limit']}"
    )
    print(f"{'user_id':34} {'status':8} {'role':7} {'admitted_by':12} {'last seen':20} email")
    for u in result["users"]:
        seen = (u["last_seen_at"] or "-")[:19]
        print(
            f"{u['user_id']:34} {u['status']:8} {u['role']:7} {u['admitted_by']:12}"
            f" {seen:20} {(u['email'] or '') if emails else mask(u['email'])}"
        )


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    sub = parser.add_subparsers(dest="cmd", required=True)
    listing = sub.add_parser("list")
    listing.add_argument(
        "--emails", action="store_true", help="show full emails (local use; not in CI logs)"
    )
    add = sub.add_parser("add")
    add.add_argument("user_id")
    add.add_argument("--reader", action="store_true", help="read-only (default: writer)")
    for name in ("restore", "remove"):
        sub.add_parser(name).add_argument("user_id")
    role = sub.add_parser("role")
    role.add_argument("user_id")
    role.add_argument("role", choices=["reader", "writer"])
    args = parser.parse_args()

    if args.cmd == "list":
        show_list(call("GET", ""), args.emails)
        return
    if not USER_ID.match(args.user_id):
        sys.exit("user_id looks like user_01ABC… (WorkOS user id; the person sees it in `ping`)")
    path = f"/{args.user_id}"
    if args.cmd == "add":
        result = call("POST", path, {"role": "reader" if args.reader else "writer"})
    elif args.cmd == "restore":
        result = call("POST", path, {})
    elif args.cmd == "role":
        result = call("PATCH", path, {"role": args.role})
    else:
        result = call("DELETE", path)
    print(f"{result['user_id']}: {result['status']}, {result['role']}")


if __name__ == "__main__":
    main()
