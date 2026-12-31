"""Focused unit tests for UTC ISO serialization in session routes."""

import ast
from datetime import datetime, timedelta, timezone
from pathlib import Path
import unittest

REPO_ROOT = Path(__file__).resolve().parent.parent
SESSION_ROUTES_PATH = REPO_ROOT / "routes" / "session_routes.py"


def _parse_session_routes() -> ast.Module:
    return ast.parse(
        SESSION_ROUTES_PATH.read_text(encoding="utf-8"),
        filename=str(SESSION_ROUTES_PATH),
    )


def _find_function(tree: ast.AST, name: str) -> ast.FunctionDef:
    for node in ast.walk(tree):
        if isinstance(node, ast.FunctionDef) and node.name == name:
            return node
    raise AssertionError(f"Function {name!r} not found in {SESSION_ROUTES_PATH}")


def _load_utc_iso():
    tree = _parse_session_routes()
    func_node = _find_function(tree, "_utc_iso")
    module = ast.Module(body=[func_node], type_ignores=[])
    namespace = {}
    exec(compile(module, str(SESSION_ROUTES_PATH), "exec"), namespace)
    return namespace["_utc_iso"]


def _is_utc_iso_call(node: ast.AST, field_name: str) -> bool:
    return (
        isinstance(node, ast.Call)
        and isinstance(node.func, ast.Name)
        and node.func.id == "_utc_iso"
        and len(node.args) == 1
        and isinstance(node.args[0], ast.Attribute)
        and node.args[0].attr == field_name
    )


def _collect_ifexp_leaves(node: ast.AST) -> list[ast.AST]:
    if isinstance(node, ast.IfExp):
        return _collect_ifexp_leaves(node.body) + _collect_ifexp_leaves(node.orelse)
    return [node]


class TestUtcIsoHelper(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.utc_iso = staticmethod(_load_utc_iso())

    def test_naive_datetime_gets_z_suffix(self):
        dt = datetime(2026, 5, 1, 12, 30, 45)
        self.assertEqual(self.utc_iso(dt), "2026-05-01T12:30:45Z")

    def test_naive_datetime_with_microseconds_gets_z_suffix(self):
        dt = datetime(2026, 5, 1, 12, 30, 45, 123456)
        self.assertEqual(self.utc_iso(dt), "2026-05-01T12:30:45.123456Z")

    def test_aware_utc_datetime_keeps_offset(self):
        dt = datetime(2026, 5, 1, 12, 30, 45, tzinfo=timezone.utc)
        result = self.utc_iso(dt)
        self.assertEqual(result, "2026-05-01T12:30:45+00:00")
        self.assertFalse(result.endswith("Z"))

    def test_aware_non_utc_datetime_keeps_offset(self):
        tz = timezone(timedelta(hours=-5))
        dt = datetime(2026, 5, 1, 7, 30, 45, tzinfo=tz)
        result = self.utc_iso(dt)
        self.assertEqual(result, "2026-05-01T07:30:45-05:00")
        self.assertFalse(result.endswith("Z"))

    def test_none_returns_none(self):
        self.assertIsNone(self.utc_iso(None))


class TestSessionRoutesUseUtcIso(unittest.TestCase):
    def test_list_sessions_uses_utc_iso_for_session_timestamps(self):
        tree = _parse_session_routes()
        list_sessions = _find_function(tree, "list_sessions")

        # No bare .isoformat() on created_at, updated_at, or last_message_at
        target_fields = {"created_at", "updated_at", "last_message_at"}
        bare_isoformat_hits = []
        for node in ast.walk(list_sessions):
            if (
                isinstance(node, ast.Call)
                and isinstance(node.func, ast.Attribute)
                and node.func.attr == "isoformat"
                and isinstance(node.func.value, ast.Attribute)
                and node.func.value.attr in target_fields
            ):
                bare_isoformat_hits.append((node.lineno, node.func.value.attr))
        self.assertEqual(
            bare_isoformat_hits,
            [],
            f"Found bare .isoformat() calls in list_sessions: {bare_isoformat_hits}",
        )

        # Verify created_at, updated_at, and last_message_at entries in sessions.append({...})
        session_dict = None
        for node in ast.walk(list_sessions):
            if (
                isinstance(node, ast.Call)
                and isinstance(node.func, ast.Attribute)
                and node.func.attr == "append"
                and len(node.args) == 1
                and isinstance(node.args[0], ast.Dict)
            ):
                keys = {
                    k.value for k in node.args[0].keys if isinstance(k, ast.Constant)
                }
                if target_fields.issubset(keys):
                    session_dict = {
                        k.value: v
                        for k, v in zip(node.args[0].keys, node.args[0].values)
                        if isinstance(k, ast.Constant)
                    }
                    break
        self.assertIsNotNone(session_dict, "Could not locate session dict in list_sessions")
        self.assertTrue(
            _is_utc_iso_call(session_dict["created_at"], "created_at"),
            "created_at should be serialized via _utc_iso(s.created_at)",
        )
        self.assertTrue(
            _is_utc_iso_call(session_dict["updated_at"], "updated_at"),
            "updated_at should be serialized via _utc_iso(s.updated_at)",
        )
        self.assertIsInstance(session_dict["last_message_at"], ast.Name)
        self.assertEqual(session_dict["last_message_at"].id, "last_message_at")

        # Verify all fallback branches of last_message_at use _utc_iso(...)
        last_msg_assign = None
        for node in ast.walk(list_sessions):
            if (
                isinstance(node, ast.Assign)
                and len(node.targets) == 1
                and isinstance(node.targets[0], ast.Name)
                and node.targets[0].id == "last_message_at"
            ):
                last_msg_assign = node
                break
        self.assertIsNotNone(last_msg_assign, "Could not locate last_message_at assignment")
        leaves = _collect_ifexp_leaves(last_msg_assign.value)
        self.assertEqual(len(leaves), 3, f"Expected 3 fallback branches, got {len(leaves)}")
        for leaf, expected_field in zip(
            leaves, ("last_message_at", "updated_at", "created_at")
        ):
            self.assertTrue(
                _is_utc_iso_call(leaf, expected_field),
                f"Expected _utc_iso(s.{expected_field}) in last_message_at fallback",
            )

    def test_utc_iso_defined_at_module_level(self):
        tree = _parse_session_routes()
        top_level_names = {
            node.name for node in tree.body if isinstance(node, ast.FunctionDef)
        }
        self.assertIn("_utc_iso", top_level_names)
        list_sessions = _find_function(tree, "list_sessions")
        nested_names = {
            node.name for node in ast.walk(list_sessions) if isinstance(node, ast.FunctionDef)
        }
        self.assertNotIn("_utc_iso", nested_names)

    def test_list_archived_sessions_uses_utc_iso(self):
        tree = _parse_session_routes()
        archived = _find_function(tree, "list_archived_sessions")
        target_fields = {"created_at", "updated_at"}
        bare_isoformat_hits = []
        for node in ast.walk(archived):
            if (
                isinstance(node, ast.Call)
                and isinstance(node.func, ast.Attribute)
                and node.func.attr == "isoformat"
                and isinstance(node.func.value, ast.Attribute)
                and node.func.value.attr in target_fields
            ):
                bare_isoformat_hits.append((node.lineno, node.func.value.attr))
        self.assertEqual(
            bare_isoformat_hits,
            [],
            f"Found bare .isoformat() calls in list_archived_sessions: {bare_isoformat_hits}",
        )

        session_dict = None
        for node in ast.walk(archived):
            if (
                isinstance(node, ast.Call)
                and isinstance(node.func, ast.Attribute)
                and node.func.attr == "append"
                and len(node.args) == 1
                and isinstance(node.args[0], ast.Dict)
            ):
                keys = {k.value for k in node.args[0].keys if isinstance(k, ast.Constant)}
                if target_fields.issubset(keys):
                    session_dict = {
                        k.value: v
                        for k, v in zip(node.args[0].keys, node.args[0].values)
                        if isinstance(k, ast.Constant)
                    }
                    break
        self.assertIsNotNone(session_dict, "Could not locate session dict in list_archived_sessions")
        self.assertTrue(_is_utc_iso_call(session_dict["created_at"], "created_at"))
        self.assertTrue(_is_utc_iso_call(session_dict["updated_at"], "updated_at"))


class TestBotChallenge403(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        import logging
        import re
        import tempfile
        import types
        from datetime import datetime, timedelta

        path = REPO_ROOT / "services" / "search" / "content.py"
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        want_assigns = {"_CHALLENGE_TITLES", "_CHALLENGE_BODY_RE"}
        want_funcs = {"_empty_result", "_is_bot_challenge_response", "fetch_webpage_content"}
        nodes = [
            n for n in tree.body
            if (isinstance(n, ast.Assign) and any(isinstance(t, ast.Name) and t.id in want_assigns for t in n.targets))
            or (isinstance(n, ast.FunctionDef) and n.name in want_funcs)
        ]

        class _FakeHTTPStatusError(Exception):
            def __init__(self, msg, response):
                super().__init__(msg)
                self.response = response

        class _FakeRequestError(Exception):
            pass

        class _FakeRateLimitError(Exception):
            pass

        class _FakeBodyTooLargeError(Exception):
            pass

        fake_httpx = types.SimpleNamespace(
            HTTPStatusError=_FakeHTTPStatusError,
            RequestError=_FakeRequestError,
        )
        cls._fake_http_status_error = _FakeHTTPStatusError
        cls._tmp_dir = tempfile.TemporaryDirectory()
        cls.cache_dir = Path(cls._tmp_dir.name)
        cls.cache_writes = []

        def _fake_cache_result(*args, **kwargs):
            cls.cache_writes.append((args, kwargs))

        ns = {
            "re": re,
            "json": __import__("json"),
            "os": __import__("os"),
            "time": __import__("time"),
            "datetime": datetime,
            "timedelta": timedelta,
            "logger": logging.getLogger("test.content"),
            "error_logger": logging.getLogger("test.content.error"),
            "httpx": fake_httpx,
            "RateLimitError": _FakeRateLimitError,
            "BodyTooLargeError": _FakeBodyTooLargeError,
            "WEB_FETCH_SOFT_MAX_BYTES": 1_000_000,
            "WEB_FETCH_HARD_MAX_BYTES": 5_000_000,
            "CONTENT_CACHE_DIR": cls.cache_dir,
            "content_cache_index": {},
            "generate_cache_key": lambda s: "testkey",
            "_request_user_agent": lambda url: "TestUA/1.0",
            "_cache_result": _fake_cache_result,
        }
        exec(compile(ast.Module(body=nodes, type_ignores=[]), str(path), "exec"), ns)
        cls._ns = ns
        cls.fetch_webpage_content = staticmethod(ns["fetch_webpage_content"])

    @classmethod
    def tearDownClass(cls):
        cls._tmp_dir.cleanup()

    def setUp(self):
        self.__class__.cache_writes.clear()

    def _make_response(self, status_code, headers, text):
        error_cls = self._fake_http_status_error

        class _FakeResponse:
            def __init__(self):
                self.status_code = status_code
                self.headers = headers
                self.text = text
                self.content = text.encode("utf-8")

            def raise_for_status(self):
                if self.status_code >= 400:
                    raise error_cls(f"Client error '{self.status_code}'", self)

        return _FakeResponse()

    def test_403_cf_mitigated_challenge_returns_access_challenge(self):
        url = "https://example.com/protected"
        self._ns["_get_public_url"] = lambda *a, **kw: self._make_response(
            403, {"CF-Mitigated": "challenge", "Content-Type": "text/html"}, "<html></html>"
        )
        result = self.fetch_webpage_content(url)
        self.assertFalse(result["success"])
        self.assertEqual(result.get("error_kind"), "access_challenge")
        self.assertIn("Do not retry this URL", result["error"])
        self.assertEqual(self.__class__.cache_writes, [])

    def test_403_cloudflare_just_a_moment_without_cf_mitigated(self):
        url = "https://example.com/cf"
        self._ns["_get_public_url"] = lambda *a, **kw: self._make_response(
            403,
            {"Server": "cloudflare", "Content-Type": "text/html"},
            "<html><head><title>Just a moment...</title></head><body>Checking</body></html>",
        )
        result = self.fetch_webpage_content(url)
        self.assertFalse(result["success"])
        self.assertEqual(result.get("error_kind"), "access_challenge")
        self.assertEqual(self.__class__.cache_writes, [])

    def test_403_generic_non_challenge_keeps_plain_http_403(self):
        url = "https://example.com/forbidden"
        self._ns["_get_public_url"] = lambda *a, **kw: self._make_response(
            403,
            {"Server": "nginx", "Content-Type": "text/html"},
            "<html><head><title>403 Forbidden</title></head><body>Access denied.</body></html>",
        )
        result = self.fetch_webpage_content(url)
        self.assertFalse(result["success"])
        self.assertNotEqual(result.get("error_kind"), "access_challenge")
        self.assertTrue(result["error"].startswith("HTTP 403:"))


class TestCanonicalEngineWebFetchNoEffectStatus(unittest.TestCase):
    def test_web_fetch_no_effect_status_wording(self):
        path = REPO_ROOT / "src" / "agent_runtime" / "canonical_engine.py"
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        target_if = None
        for node in ast.walk(tree):
            if (
                isinstance(node, ast.If)
                and isinstance(node.test, ast.Name)
                and node.test.id == "web_fetch_no_effect"
            ):
                target_if = node
                break
        self.assertIsNotNone(target_if, "Expected `if web_fetch_no_effect:` branch in canonical_engine.py")

        def _extract_status_str(stmts):
            for stmt in stmts:
                if (
                    isinstance(stmt, ast.Assign)
                    and len(stmt.targets) == 1
                    and isinstance(stmt.targets[0], ast.Name)
                    and stmt.targets[0].id == "status"
                    and isinstance(stmt.value, ast.Constant)
                    and isinstance(stmt.value.value, str)
                ):
                    return stmt.value.value
            return None

        wf_status = _extract_status_str(target_if.body)
        default_status = _extract_status_str(target_if.orelse)
        self.assertIsNotNone(wf_status)
        self.assertIsNotNone(default_status)
        self.assertIn("read-only fetch", wf_status)
        self.assertNotIn("confirmed by comparing them before and after dispatch", wf_status)
        self.assertIn("confirmed by comparing them before and after dispatch", default_status)


class TestRequestUserAgent(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        import os
        from urllib.parse import urlsplit

        path = Path(__file__).resolve().parents[1] / "services" / "search" / "content.py"
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        want_assigns = {"_WIKIMEDIA_HOST_SUFFIXES", "_DEFAULT_WIKIMEDIA_USER_AGENT"}
        nodes = [
            n for n in tree.body
            if (isinstance(n, ast.Assign) and any(isinstance(t, ast.Name) and t.id in want_assigns for t in n.targets))
            or (isinstance(n, ast.FunctionDef) and n.name == "_request_user_agent")
        ]
        ns = {"os": os, "urlsplit": urlsplit, "WEB_FETCH_USER_AGENT": "DefaultUA/1.0"}
        exec(compile(ast.Module(body=nodes, type_ignores=[]), str(path), "exec"), ns)
        cls.request_user_agent = staticmethod(ns["_request_user_agent"])
        cls.default_wikimedia_ua = ns["_DEFAULT_WIKIMEDIA_USER_AGENT"]

    def test_wikimedia_hosts_get_descriptive_ua(self):
        for url in (
            "https://en.wikipedia.org/wiki/Ghoul_(Fallout)",
            "https://wikipedia.org/wiki/Main_Page",
            "https://commons.wikimedia.org./wiki/File:Test.png",
            "https://www.wikidata.org/wiki/Q42",
        ):
            self.assertEqual(self.request_user_agent(url), self.default_wikimedia_ua, url)

    def test_spoofed_or_non_wikimedia_hosts_get_default_ua(self):
        for url in (
            "https://evilwikipedia.org/foo",
            "https://fallout.fandom.com/wiki/Ghoul",
            "https://example.com/",
        ):
            self.assertEqual(self.request_user_agent(url), "DefaultUA/1.0", url)

    def test_empty_env_override_falls_back_to_default(self):
        import os
        old = os.environ.get("WEB_FETCH_WIKIMEDIA_USER_AGENT")
        try:
            os.environ["WEB_FETCH_WIKIMEDIA_USER_AGENT"] = ""
            self.assertEqual(
                self.request_user_agent("https://en.wikipedia.org/wiki/Test"),
                self.default_wikimedia_ua,
            )
        finally:
            if old is None:
                os.environ.pop("WEB_FETCH_WIKIMEDIA_USER_AGENT", None)
            else:
                os.environ["WEB_FETCH_WIKIMEDIA_USER_AGENT"] = old


if __name__ == "__main__":
    unittest.main()
