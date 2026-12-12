"""A sync's stray print() goes to stderr: stdout carries only Singer messages (the loader's input)."""

from __future__ import annotations

import json
import subprocess
import sys
import textwrap

TAP = textwrap.dedent(
    """
    import sys
    from singer_sdk import Stream
    from singer_sdk import typing as th
    from singer_playwright.tap import PlaywrightTap


    class Rows(Stream):
        name = "rows"
        schema = th.PropertiesList(th.Property("id", th.IntegerType)).to_dict()

        def get_records(self, context):
            print("Waiting for Spider table (rate-plans)… 10s")
            yield {"id": 1}


    class Tap(PlaywrightTap):
        name = "tap-guard-test"

        def discover_streams(self):
            return [Rows(self)]

        def sync_all(self):
            try:
                super().sync_all()
            finally:
                print("signed out")


    Tap(config={"storage_state_path": "unused.json"}, validate_config=False).sync_all()
    print("after the sync")
    """
)


def test_prints_during_a_sync_go_to_stderr() -> None:
    done = subprocess.run([sys.executable, "-c", TAP], capture_output=True, text=True, check=True)
    lines = done.stdout.splitlines()
    assert lines[-1] == "after the sync"  # stdout is restored once the sync ends
    messages = [json.loads(line) for line in lines[:-1]]
    assert {m["type"] for m in messages} >= {"SCHEMA", "RECORD", "STATE"}
    assert "Waiting for Spider table (rate-plans)… 10s" in done.stderr
    assert "signed out" in done.stderr  # a subclass's own sync_all (its teardown) is guarded too
