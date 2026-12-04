import io
import json
import unittest
import urllib.error
from unittest.mock import patch

from etna import stdio_shim as shim

URL = "http://localhost:1/mcp/kit"


def replying(text):
    return lambda url, body, timeout: text


def raising(exc):
    def post(url, body, timeout):
        raise exc
    return post


class HandleMessageTests(unittest.TestCase):
    def test_notification_gets_no_reply_even_if_server_says_null(self):
        note = {"jsonrpc": "2.0", "method": "notifications/initialized"}
        for text in ("null", "", '{"jsonrpc":"2.0","id":null,"result":{}}'):
            self.assertIsNone(shim.handle_message(note, URL, post=replying(text)))

    def test_request_reply_is_passed_through(self):
        reply = {"jsonrpc": "2.0", "id": 7, "result": {"tools": []}}
        got = shim.handle_message({"jsonrpc": "2.0", "id": 7, "method": "tools/list"}, URL,
                                  post=replying(json.dumps(reply)))
        self.assertEqual(got, reply)

    def test_request_with_empty_or_null_body_gets_an_error_not_null(self):
        for text in ("", "null", "not json", "[1, 2]"):
            got = shim.handle_message({"jsonrpc": "2.0", "id": 3, "method": "x"}, URL, post=replying(text))
            self.assertEqual(got["id"], 3)
            self.assertIn("error", got)

    def test_unreachable_server_and_timeout_become_errors(self):
        req = {"jsonrpc": "2.0", "id": "a", "method": "tools/call"}
        got = shim.handle_message(req, URL, post=raising(urllib.error.URLError("refused")))
        self.assertEqual((got["id"], got["error"]["code"]), ("a", -32603))
        got = shim.handle_message(req, URL, post=raising(TimeoutError()), timeout=5)
        self.assertIn("5s", got["error"]["message"])

    def test_http_error_with_jsonrpc_body_is_forwarded(self):
        body = json.dumps({"jsonrpc": "2.0", "id": 1, "error": {"code": -32700, "message": "Parse error"}})
        err = urllib.error.HTTPError(URL, 400, "Bad Request", {}, io.BytesIO(body.encode()))
        got = shim.handle_message({"jsonrpc": "2.0", "id": 1, "method": "x"}, URL, post=raising(err))
        self.assertEqual(got["error"]["code"], -32700)

    def test_unexpected_exception_does_not_escape(self):
        got = shim.handle_message({"jsonrpc": "2.0", "id": 2, "method": "x"}, URL, post=raising(RuntimeError("boom")))
        self.assertIn("boom", got["error"]["message"])
        self.assertIsNone(shim.handle_message({"jsonrpc": "2.0", "method": "notifications/x"}, URL,
                                              post=raising(RuntimeError("boom"))))


class RunShimTests(unittest.TestCase):
    def test_stdout_only_carries_reply_objects(self):
        lines = "\n".join([
            json.dumps({"jsonrpc": "2.0", "id": 1, "method": "initialize"}),
            json.dumps({"jsonrpc": "2.0", "method": "notifications/initialized"}),
            "garbage",
            "",
            json.dumps({"jsonrpc": "2.0", "id": 2, "method": "tools/list"}),
        ]) + "\n"

        def post(url, body, timeout):
            if "id" not in body:
                return ""  # 202, no body
            return json.dumps({"jsonrpc": "2.0", "id": body["id"], "result": {}})

        out = io.StringIO()
        with patch.object(shim, "_post", post), patch("sys.stdin", io.StringIO(lines)), \
                patch("sys.stdout", out), patch("sys.stderr", io.StringIO()):
            shim.run_shim(1, "kit")
        replies = [json.loads(l) for l in out.getvalue().splitlines()]
        self.assertEqual([r["id"] for r in replies], [1, 2])
        self.assertTrue(all(isinstance(r, dict) for r in replies))


if __name__ == "__main__":
    unittest.main()
