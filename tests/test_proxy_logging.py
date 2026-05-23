from __future__ import annotations

import json
import logging
import threading
import unittest
from io import StringIO
from unittest.mock import patch

from alpha_backtest_lab.proxy.logging_config import (
    RequestContext,
    _JsonFormatter,
    _RequestFilter,
    _TextFormatter,
    get_logger,
    new_request_id,
    set_request_context,
    setup_logging,
)


class TestNewRequestId(unittest.TestCase):
    def test_generates_unique_ids(self):
        ids = {new_request_id() for _ in range(100)}
        self.assertEqual(len(ids), 100)

    def test_id_length(self):
        rid = new_request_id()
        self.assertEqual(len(rid), 32)
        self.assertRegex(rid, r"^[0-9a-f]+$")


class TestRequestContext(unittest.TestCase):
    def test_as_dict_full(self):
        ctx = RequestContext(
            request_id="abc123",
            method="POST",
            path="/vergex/kronos/v1/chat/completions",
            platform="Vergex",
            agent="Kronos",
            client_ip="10.0.0.1",
        )
        d = ctx.as_dict()
        self.assertEqual(d["request_id"], "abc123")
        self.assertEqual(d["method"], "POST")
        self.assertEqual(d["path"], "/vergex/kronos/v1/chat/completions")
        self.assertEqual(d["platform"], "Vergex")
        self.assertEqual(d["agent"], "Kronos")
        self.assertEqual(d["client_ip"], "10.0.0.1")

    def test_as_dict_empty_fields_omitted(self):
        ctx = RequestContext(request_id="abc123")
        d = ctx.as_dict()
        self.assertIn("request_id", d)
        self.assertNotIn("method", d)
        self.assertNotIn("platform", d)

    def test_short_id(self):
        ctx = RequestContext(request_id="abcdef1234567890abcdef1234567890")
        self.assertEqual(ctx.short_id(), "abcdef12")

    def test_short_id_empty(self):
        ctx = RequestContext()
        self.assertEqual(ctx.short_id(), "-")


class TestRequestFilterThreadSafety(unittest.TestCase):
    def test_filter_injects_context(self):
        ctx = RequestContext(request_id="test123", method="GET", path="/healthz")
        _RequestFilter.set_context(ctx)
        try:
            record = logging.LogRecord("test", logging.INFO, "", 0, "hello", (), None)
            f = _RequestFilter()
            self.assertTrue(f.filter(record))
            self.assertEqual(record.request_id, "test123")
            self.assertEqual(record.method, "GET")
            self.assertEqual(record.path, "/healthz")
            self.assertEqual(record.short_rid, "test123"[:8])
        finally:
            _RequestFilter.set_context(None)

    def test_filter_without_context(self):
        _RequestFilter.set_context(None)
        record = logging.LogRecord("test", logging.INFO, "", 0, "hello", (), None)
        f = _RequestFilter()
        self.assertTrue(f.filter(record))
        self.assertEqual(record.short_rid, "-")

    def test_thread_isolation(self):
        results = {}
        barrier = threading.Barrier(2)

        def worker(thread_id, ctx):
            _RequestFilter.set_context(ctx)
            barrier.wait()
            results[thread_id] = _RequestFilter.get_context()
            barrier.wait()
            _RequestFilter.set_context(None)

        ctx_a = RequestContext(request_id="thread_a", method="POST")
        ctx_b = RequestContext(request_id="thread_b", method="GET")
        t1 = threading.Thread(target=worker, args=("a", ctx_a))
        t2 = threading.Thread(target=worker, args=("b", ctx_b))
        t1.start()
        t2.start()
        t1.join(timeout=5)
        t2.join(timeout=5)
        self.assertEqual(results["a"].request_id, "thread_a")
        self.assertEqual(results["b"].request_id, "thread_b")


class TestTextFormatter(unittest.TestCase):
    def test_format_with_context(self):
        ctx = RequestContext(request_id="abc12345", method="POST", path="/test", platform="Vergex", agent="Kronos")
        _RequestFilter.set_context(ctx)
        try:
            fmt = _TextFormatter(fmt="%(levelname)s - %(message)s", datefmt="%H:%M:%S")
            record = logging.LogRecord("alpha_proxy.server", logging.INFO, "", 0, "test message", (), None)
            _RequestFilter().filter(record)
            output = fmt.format(record)
            self.assertIn("[abc12345 POST /test Vergex Kronos]", output)
            self.assertIn("test message", output)
        finally:
            _RequestFilter.set_context(None)

    def test_format_without_context(self):
        _RequestFilter.set_context(None)
        fmt = _TextFormatter(fmt="%(levelname)s - %(message)s")
        record = logging.LogRecord("alpha_proxy.server", logging.INFO, "", 0, "plain message", (), None)
        _RequestFilter().filter(record)
        output = fmt.format(record)
        self.assertNotIn("[", output)
        self.assertIn("plain message", output)


class TestJsonFormatter(unittest.TestCase):
    def test_format_produces_valid_json(self):
        ctx = RequestContext(request_id="abc123", method="POST", path="/test")
        _RequestFilter.set_context(ctx)
        try:
            fmt = _JsonFormatter()
            record = logging.LogRecord("alpha_proxy.server", logging.INFO, "", 0, "test message", (), None)
            _RequestFilter().filter(record)
            output = fmt.format(record)
            data = json.loads(output)
            self.assertEqual(data["level"], "INFO")
            self.assertEqual(data["logger"], "alpha_proxy.server")
            self.assertEqual(data["msg"], "test message")
            self.assertEqual(data["request_id"], "abc123")
            self.assertEqual(data["method"], "POST")
            self.assertIn("ts", data)
        finally:
            _RequestFilter.set_context(None)

    def test_format_includes_exception(self):
        _RequestFilter.set_context(None)
        fmt = _JsonFormatter()
        try:
            raise ValueError("test error")
        except ValueError:
            record = logging.LogRecord("alpha_proxy.server", logging.ERROR, "", 0, "error", (), (None, None, None))
            record.exc_text = "ValueError: test error"
            output = fmt.format(record)
            data = json.loads(output)
            self.assertIn("exception", data)
            self.assertIn("ValueError: test error", data["exception"])


class TestSetupLogging(unittest.TestCase):
    def setUp(self):
        logger = logging.getLogger("alpha_proxy")
        logger.handlers.clear()

    def tearDown(self):
        logger = logging.getLogger("alpha_proxy")
        logger.handlers.clear()

    def test_idempotent_setup(self):
        logger1 = setup_logging()
        handler_count = len(logger1.handlers)
        logger2 = setup_logging()
        self.assertEqual(len(logger2.handlers), handler_count)
        self.assertIs(logger1, logger2)

    @patch.dict("os.environ", {"ALPHA_PROXY_LOG_LEVEL": "DEBUG"})
    def test_env_level_debug(self):
        logger = logging.getLogger("alpha_proxy")
        logger.handlers.clear()
        logger = setup_logging()
        self.assertEqual(logger.level, logging.DEBUG)

    @patch.dict("os.environ", {"ALPHA_PROXY_LOG_FORMAT": "json"})
    def test_env_format_json(self):
        logger = logging.getLogger("alpha_proxy")
        logger.handlers.clear()
        logger = setup_logging()
        self.assertIsInstance(logger.handlers[0].formatter, _JsonFormatter)

    def test_default_level_is_info(self):
        with patch.dict("os.environ", {}, clear=True):
            logger = logging.getLogger("alpha_proxy")
            logger.handlers.clear()
            logger = setup_logging()
            self.assertEqual(logger.level, logging.INFO)

    def test_get_logger_child(self):
        child = get_logger("server")
        self.assertEqual(child.name, "alpha_proxy.server")

    def test_get_logger_root(self):
        root = get_logger()
        self.assertEqual(root.name, "alpha_proxy")


class TestLoggingIntegration(unittest.TestCase):
    def test_request_context_propagates_to_log_output(self):
        logger = logging.getLogger("alpha_proxy.test")
        logger.handlers.clear()
        logger.setLevel(logging.DEBUG)
        stream = StringIO()
        handler = logging.StreamHandler(stream)
        handler.setLevel(logging.DEBUG)
        handler.addFilter(_RequestFilter())
        fmt = _TextFormatter(fmt="%(levelname)s - %(message)s")
        handler.setFormatter(fmt)
        logger.addHandler(handler)

        ctx = RequestContext(request_id="abcd1234", method="POST", path="/test")
        _RequestFilter.set_context(ctx)
        try:
            logger.info("test log message")
        finally:
            _RequestFilter.set_context(None)

        output = stream.getvalue()
        self.assertIn("abcd1234", output)
        self.assertIn("POST", output)
        self.assertIn("test log message", output)


if __name__ == "__main__":
    unittest.main()