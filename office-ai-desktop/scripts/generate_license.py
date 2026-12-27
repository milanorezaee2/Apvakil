"""SELLER TOOL - generate an activation key for a customer's machine code.

Usage (on the seller's own PC, never ship this file's secret to customers):

    set OFFICE_LICENSE_SECRET=<your private secret>   (Windows, same value
                                                       used when building)
    python scripts/generate_license.py --machine XXXX-XXXX-XXXX-XXXX \
        --customer "دفتر حقوقی آقای رضایی" --days 365

--days omitted  -> perpetual license.
The customer reads their machine code from the app's activation screen
and dictates it to you; you send back the printed key.
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "backend"))
import license as lic  # noqa: E402


def main() -> None:
    ap = argparse.ArgumentParser(description="Generate an activation key")
    ap.add_argument("--machine", required=True,
                    help="Machine code shown in the customer's app")
    ap.add_argument("--customer", default="", help="Customer name (label)")
    ap.add_argument("--plan", default="standard")
    ap.add_argument("--days", type=int, default=None,
                    help="Validity in days; omit for perpetual")
    args = ap.parse_args()
    key = lic.make_key(args.machine, args.customer, args.plan, args.days)
    print()
    print("Activation key (send this to the customer):")
    print()
    print("   ", key)
    print()
    print(f"Machine : {args.machine}")
    print(f"Customer: {args.customer or '-'}")
    print(f"Plan    : {args.plan}")
    print(f"Expires : {args.days} days from today" if args.days else "Expires : never (perpetual)")


if __name__ == "__main__":
    main()
