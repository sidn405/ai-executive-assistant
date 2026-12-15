#!/usr/bin/env python3
"""Sums up how long callers waited for the assistant's first words.

Reads log lines on standard input and uses only the `call_reply_timing` lines, which hold no
words, numbers or names. For example:

    railway logs --service app | scripts/reply-timings.py

The time runs from Twilio handing over what the caller said to our first words going back.
Twilio's own share, noticing the caller stopped and speaking our text, comes on top.
"""

import re
import statistics
import sys

LINE = re.compile(r'kind="?(\w+)"?.*?ms=(\d+).*?lookups=(\d+).*?after_hold=(\w+)')
TIMING = "call_reply_timing"


def summarise(lines: list[str]) -> str:
    first: list[int] = []  # the first thing the caller heard, whatever it was
    kinds: dict[str, int] = {}
    with_lookup: list[int] = []
    for line in lines:
        if TIMING not in line:
            continue
        found = LINE.search(line)
        if not found:
            continue
        kind, ms, lookups, after_hold = found[1], int(found[2]), int(found[3]), found[4]
        kinds[kind] = kinds.get(kind, 0) + 1
        if after_hold.lower() == "true":
            continue  # the hold was already the first thing heard
        first.append(ms)
        if lookups:
            with_lookup.append(ms)
    if not first:
        return "No reply timings found."

    def line_for(name: str, values: list[int]) -> str:
        if len(values) < 2:
            return f"{name}: {len(values)} replies"
        p95 = statistics.quantiles(values, n=20, method="inclusive")[18]
        return (
            f"{name}: {len(values)} replies, median {statistics.median(values) / 1000:.2f} s, "
            f"95th percentile {p95 / 1000:.2f} s, slowest {max(values) / 1000:.2f} s"
        )

    counts = ", ".join(f"{k} {v}" for k, v in sorted(kinds.items()))
    return "\n".join(
        [
            line_for("All replies", first),
            line_for("Replies after a lookup", with_lookup),
            f"Kinds: {counts}",
        ]
    )


if __name__ == "__main__":
    print(summarise(sys.stdin.readlines()))
