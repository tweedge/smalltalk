#!/usr/bin/env python3
"""Sanity tests for the frozen representative battery (stdlib only, typed)."""

from __future__ import annotations

import json
import re
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
BATTERY = ROOT / "bench" / "ha_real_battery.json"
if str(ROOT / "bench") not in sys.path:
    sys.path.insert(0, str(ROOT / "bench"))

import ha_benchmark  # type: ignore[import-not-found]  # noqa: E402

FORBIDDEN = re.compile(
    r"Chris|Luca|Rochester|KROC|172\.25\.111\.11|Apollo|Gaming PC|Golf Cart|Unraid|Shelly|Barn",
    re.I,
)


class TestRealBatteryFile(unittest.TestCase):
    """The committed battery is well-formed and sanitized."""

    def setUp(self) -> None:
        self.battery = json.loads(BATTERY.read_text())

    def test_shape(self) -> None:
        self.assertIn("system", self.battery)
        self.assertIn("tools", self.battery)
        self.assertIsInstance(self.battery["cases"], list)
        self.assertGreaterEqual(len(self.battery["cases"]), 10)
        self.assertEqual(len(self.battery["tools"]), 17)

    def test_sanitized(self) -> None:
        raw = BATTERY.read_text()
        self.assertIsNone(FORBIDDEN.search(raw))

    def test_cases_have_user_message_and_expectation(self) -> None:
        for case in self.battery["cases"]:
            self.assertIn("id", case)
            self.assertIn("messages", case)
            self.assertIn("expect", case)
            self.assertTrue(any(m.get("role") == "user" for m in case["messages"]))


class TestRealCaseCheck(unittest.TestCase):
    """_real_case_check scoring semantics."""

    def test_timing_case_always_passes(self) -> None:
        ok, why = ha_benchmark._real_case_check({"expect": {"kind": "timing"}}, "", [])
        self.assertTrue(ok)
        self.assertEqual(why, "")

    def test_tool_required(self) -> None:
        sc = {"expect": {"tool": "search_wikipedia", "args": {"query": "donaldson"}}}
        ok, _ = ha_benchmark._real_case_check(
            sc, "", [{"name": "search_wikipedia", "args": {"query": "Jimmy Donaldson"}}])
        self.assertTrue(ok)
        ok, why = ha_benchmark._real_case_check(
            sc, "", [{"name": "calculate", "args": {}}])
        self.assertFalse(ok)
        self.assertIn("not in", why)
        ok, why = ha_benchmark._real_case_check(sc, "", [])
        self.assertFalse(ok)
        self.assertIn("no tool call", why)

    def test_tool_argument_mismatch(self) -> None:
        sc = {"expect": {"tool": "search_wikipedia", "args": {"query": "donaldson"}}}
        ok, why = ha_benchmark._real_case_check(
            sc, "", [{"name": "search_wikipedia", "args": {"query": "something else"}}])
        self.assertFalse(ok)
        self.assertIn("lacks", why)

    def test_allow_answer(self) -> None:
        sc = {"expect": {"tool": "search_wikipedia", "allow_answer": True,
                         "require_all": ["meaning"], "max_words": 20}}
        ok, _ = ha_benchmark._real_case_check(sc, "The meaning of life is subjective.", [])
        self.assertTrue(ok)
        ok, why = ha_benchmark._real_case_check(
            sc, "I am not sure.", [])
        self.assertFalse(ok)
        self.assertIn("missing", why)

    def test_allow_tool(self) -> None:
        sc = {"expect": {"tool": None, "allow_tool": ["homeassistant__GetLiveContext"],
                         "require_all": ["45"]}}
        ok, _ = ha_benchmark._real_case_check(
            sc, "", [{"name": "homeassistant__GetLiveContext", "args": {}}])
        self.assertTrue(ok)
        # an irrelevant continuing call is rejected
        ok, why = ha_benchmark._real_case_check(
            sc, "", [{"name": "search_wikipedia", "args": {}}])
        self.assertFalse(ok)
        self.assertIn("not in", why)
        # more than one continuing call is rejected
        ok, why = ha_benchmark._real_case_check(
            sc, "", [{"name": "homeassistant__GetLiveContext", "args": {}},
                     {"name": "homeassistant__GetLiveContext", "args": {}}])
        self.assertFalse(ok)
        self.assertIn("expected at most 1", why)
        # with no call, content is checked normally
        ok, why = ha_benchmark._real_case_check(sc, "It is 45 degrees.", [])
        self.assertTrue(ok)
        ok, why = ha_benchmark._real_case_check(sc, "It is warm.", [])
        self.assertFalse(ok)
        self.assertIn("missing", why)

    def test_undeclared_tool_rejected(self) -> None:
        sc = {"expect": {"tool": None, "allow_tool": True}}
        ok, why = ha_benchmark._real_case_check(
            sc, "", [{"name": "llm__GetDateTime", "args": {}}], declared_tools={"calculate"})
        self.assertFalse(ok)
        self.assertIn("undeclared tool", why)

    def test_matched_call_args_not_first_call(self) -> None:
        sc = {"expect": {"tool": "search_wikipedia", "args": {"query": "donaldson"}}}
        ok, why = ha_benchmark._real_case_check(
            sc, "", [{"name": "calculate", "args": {}},
                     {"name": "search_wikipedia", "args": {"query": "wrong"}}])
        self.assertFalse(ok)
        self.assertIn("lacks", why)
        ok, _ = ha_benchmark._real_case_check(
            sc, "", [{"name": "calculate", "args": {}},
                     {"name": "search_wikipedia", "args": {"query": "Jimmy Donaldson"}}])
        self.assertTrue(ok)

    def test_non_dict_tool_args_fail_cleanly(self) -> None:
        sc = {"expect": {"tool": "search_wikipedia", "args": {"query": "donaldson"}}}
        for bad in (["x"], "query", 42, None):
            ok, why = ha_benchmark._real_case_check(
                sc, "", [{"name": "search_wikipedia", "args": bad}])
            self.assertFalse(ok, f"args={bad!r} should fail")
            self.assertIn("lacks", why)

    def test_numeric_args_exact(self) -> None:
        sc = {"expect": {"tool": "intent__HassStartTimer", "args": {"minutes": 15}}}
        ok, _ = ha_benchmark._real_case_check(
            sc, "", [{"name": "intent__HassStartTimer", "args": {"minutes": 15}}])
        self.assertTrue(ok)
        for bad in (150, 115, 15.5, "15 minutes"):
            ok, why = ha_benchmark._real_case_check(
                sc, "", [{"name": "intent__HassStartTimer", "args": {"minutes": bad}}])
            self.assertFalse(ok, f"minutes={bad!r} should fail")
            self.assertIn("!=", why)

    def test_no_tool_required_by_default(self) -> None:
        sc = {"expect": {"tool": None, "require_all": ["timer"]}}
        ok, why = ha_benchmark._real_case_check(
            sc, "Yes, I can manage timers.", [{"name": "intent__HassStartTimer", "args": {}}])
        self.assertFalse(ok)
        self.assertIn("expected no tool", why)
        ok, _ = ha_benchmark._real_case_check(sc, "Yes, I can manage timers.", [])
        self.assertTrue(ok)

    def test_brevity_and_keywords(self) -> None:
        sc = {"expect": {"tool": None, "require_all": ["45"], "max_words": 5}}
        ok, why = ha_benchmark._real_case_check(sc, "It is 45 degrees today", [])
        self.assertTrue(ok)
        ok, why = ha_benchmark._real_case_check(
            sc, "It is 45 degrees right now outside in the cloudy sky today", [])
        self.assertFalse(ok)
        self.assertIn("words >", why)


if __name__ == "__main__":
    unittest.main()
