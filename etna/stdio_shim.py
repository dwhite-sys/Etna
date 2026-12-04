"""
etna/stdio_shim.py — Thin bridge translating MCP JSON-RPC from stdin
to the already-running Etna server's HTTP API.

Scoping to a single kit is done via the URL path: /mcp/<kit_stem>
All shims share the same running server process.

MCP stdio rules this bridge must keep (strict clients such as Claude Desktop
validate every line and drop the connection otherwise):
  * stdout carries only JSON-RPC message objects, one per line;
  * notifications (messages without an "id") never get a response;
  * every request gets exactly one response with its id, even when the
    server is unreachable, slow, or returns an HTTP error;
  * the process keeps running until stdin closes.
Diagnostics go to stderr.
"""

import json
import os
import sys
import urllib.error
import urllib.request

# Tool calls can legitimately take minutes (launching browsers, crawling).
DEFAULT_TIMEOUT = float(os.environ.get("ETNA_STDIO_TIMEOUT", "600"))
HEADERS = {"Content-Type": "application/json", "Accept": "application/json"}


def _log(msg: str):
    print(f"[etna stdio] {msg}", file=sys.stderr, flush=True)


def _error(req_id, message: str, code: int = -32603) -> dict:
    return {"jsonrpc": "2.0", "id": req_id, "error": {"code": code, "message": message}}


def _post(url: str, body: dict, timeout: float) -> str:
    """POST one JSON-RPC message; return the response body text ('' for 202/204)."""
    req = urllib.request.Request(url, data=json.dumps(body).encode(), headers=HEADERS, method="POST")
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return resp.read().decode("utf-8", "replace")


def _parse_reply(text: str):
    text = (text or "").strip()
    if not text:
        return None
    try:
        reply = json.loads(text)
    except json.JSONDecodeError:
        return None
    return reply if isinstance(reply, dict) else None


def handle_message(body, url: str, post=None, timeout: float = DEFAULT_TIMEOUT):
    """Forward one decoded JSON-RPC message. Returns the reply dict to write, or None."""
    post = post or _post
    if not isinstance(body, dict):
        _log(f"ignoring non-object message: {str(body)[:200]}")
        return None
    is_request = "id" in body and "method" in body
    req_id = body.get("id")
    try:
        reply = _parse_reply(post(url, body, timeout))
    except urllib.error.HTTPError as e:
        try:
            reply = _parse_reply(e.read().decode("utf-8", "replace"))
        except Exception:  # noqa: BLE001
            reply = None
        if reply is None and is_request:
            reply = _error(req_id, f"Etna server returned HTTP {e.code}")
    except urllib.error.URLError as e:
        reply = _error(req_id, f"Etna server unreachable: {e.reason}") if is_request else None
    except TimeoutError:
        reply = _error(req_id, f"Etna server did not answer within {timeout:.0f}s") if is_request else None
    except Exception as e:  # noqa: BLE001 — never let one message kill the bridge
        _log(f"forwarding failed: {type(e).__name__}: {e}")
        reply = _error(req_id, f"Etna stdio bridge error: {type(e).__name__}: {e}") if is_request else None

    if not is_request:
        return None  # notifications and stray responses never get a reply
    if reply is None:
        return _error(req_id, "Etna server returned an empty response")
    return reply


def run_shim(port: int, kit_stem: str | None = None):
    """
    Read MCP JSON-RPC from stdin, forward to the Etna server, write responses to stdout.
    If kit_stem is given, scope all requests to /mcp/<kit_stem>.
    Otherwise hits /mcp for all kits.
    """
    if kit_stem:
        base_url = f"http://localhost:{port}/mcp/{kit_stem}"
    else:
        base_url = f"http://localhost:{port}/mcp"

    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            body = json.loads(line)
        except json.JSONDecodeError:
            _log(f"ignoring invalid JSON: {line[:200]}")
            continue

        for message in (body if isinstance(body, list) else [body]):
            reply = handle_message(message, base_url)
            if reply is not None:
                sys.stdout.write(json.dumps(reply, ensure_ascii=False) + "\n")
                sys.stdout.flush()
