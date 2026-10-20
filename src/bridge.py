"""本機 HTTP 橋接（改寫自 Civit Helper）：擴充功能主動 /poll 拿指令、/result 回結果。

只聽 127.0.0.1，驗證 token 與擴充功能來源；不碰、也拿不到瀏覽器 cookie。
"""
import hmac
import json
import queue
import re
import secrets
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from logger import PROJECT_ROOT, _write_log

PORT = 43191
ROOT = Path(PROJECT_ROOT)
RUNTIME = ROOT / "runtime"
TOKEN_HEADER = "X-GIP-Token"
ORIGIN_HEADER = "X-GIP-Origin"
MAX_RESULT = 60_000_000
_ORIGIN_RE = re.compile(r"chrome-extension://[a-p]{32}")


class BridgeError(RuntimeError):
    def __init__(self, message: str, code: str = "BRIDGE_ERROR"):
        super().__init__(message)
        self.code = code


def ensure_extension_config(root: Path = ROOT) -> dict:
    """產生 extension/local-config.json（port＋token），擴充功能讀它來連線。"""
    path = Path(root) / "extension" / "local-config.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    config = None
    if path.exists():
        try:
            config = json.loads(path.read_text(encoding="utf-8"))
        except ValueError:
            config = None
    if (not isinstance(config, dict) or config.get("port") != PORT
            or not isinstance(config.get("token"), str) or len(config["token"]) != 64):
        config = {"port": PORT, "token": secrets.token_hex(32)}
        path.write_text(json.dumps(config), encoding="utf-8")
    return config


class Bridge:
    def __init__(self, token: str | None = None, port: int = PORT):
        self.token = token or ensure_extension_config()["token"]
        self.port = port
        self.pairing_file = RUNTIME / "extension-pair.json" if token is None else None
        self.origin = None
        if self.pairing_file and self.pairing_file.exists():
            try:
                self.origin = json.loads(self.pairing_file.read_text(encoding="utf-8"))["origin"]
            except (ValueError, KeyError, OSError):
                self.origin = None
        self.queue = queue.Queue()
        self.pending = {}
        self.lock = threading.Lock()
        self.last_seen = 0.0

    # ---- 狀態 ----

    def connected(self, within_sec: float = 15) -> bool:
        with self.lock:
            busy = bool(self.pending)
        return time.time() - self.last_seen < within_sec or (busy and self.last_seen > 0)

    def reset_pairing(self) -> None:
        with self.lock:
            self.origin = None
        if self.pairing_file and self.pairing_file.exists():
            self.pairing_file.unlink()

    # ---- HTTP 伺服器 ----

    def __enter__(self):
        owner = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def allowed(self) -> bool:
                browser_origin = self.headers.get("Origin", "")
                declared = self.headers.get(ORIGIN_HEADER, "")
                origin = browser_origin or declared
                reason = None
                if self.headers.get("Host") != f"127.0.0.1:{owner.port}":
                    reason = "host_mismatch"
                elif not _ORIGIN_RE.fullmatch(origin):
                    reason = "invalid_origin"
                elif browser_origin and declared and browser_origin != declared:
                    reason = "origin_mismatch"
                elif not hmac.compare_digest(self.headers.get(TOKEN_HEADER, ""), owner.token):
                    reason = "token_mismatch"
                with owner.lock:
                    if not reason and owner.origin and owner.origin != origin:
                        reason = "paired_extension_mismatch"
                    if reason:
                        _write_log(f"bridge request rejected reason={reason}", "WARN")
                        return False
                    owner.last_seen = time.time()
                    if owner.origin is None:
                        owner.origin = origin
                        if owner.pairing_file:
                            try:
                                owner.pairing_file.parent.mkdir(parents=True, exist_ok=True)
                                owner.pairing_file.write_text(json.dumps({"origin": origin}), encoding="utf-8")
                            except OSError:
                                pass
                    return True

            def reply(self, code: int, data):
                body = json.dumps(data).encode("utf-8")
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.send_header("Cache-Control", "no-store")
                if owner.origin and self.headers.get("Origin") == owner.origin:
                    self.send_header("Access-Control-Allow-Origin", owner.origin)
                self.end_headers()
                self.wfile.write(body)

            def do_OPTIONS(self):
                origin = self.headers.get("Origin", "")
                if (self.headers.get("Host") != f"127.0.0.1:{owner.port}"
                        or not _ORIGIN_RE.fullmatch(origin)
                        or (owner.origin and owner.origin != origin)):
                    self.reply(403, {"error": "forbidden"})
                    return
                self.send_response(204)
                self.send_header("Access-Control-Allow-Origin", origin)
                self.send_header("Access-Control-Allow-Methods", "GET,POST,OPTIONS")
                self.send_header("Access-Control-Allow-Headers", f"{TOKEN_HEADER},{ORIGIN_HEADER},Content-Type")
                self.end_headers()

            def do_GET(self):
                if not self.allowed():
                    self.reply(403, {"error": "forbidden"})
                    return
                if self.path == "/health":
                    self.reply(200, {"protocol": 1, "authenticated": True})
                    return
                if self.path != "/poll":
                    self.reply(404, {})
                    return
                command = None
                while True:
                    try:
                        candidate = owner.queue.get_nowait()
                    except queue.Empty:
                        break
                    with owner.lock:
                        valid = candidate["id"] in owner.pending
                    if valid and candidate["expiresAt"] > int(time.time() * 1000):
                        command = candidate
                        break
                self.reply(200, {"command": command})

            def do_POST(self):
                if not self.allowed():
                    self.reply(403, {"error": "forbidden"})
                    return
                if self.path != "/result":
                    self.reply(404, {})
                    return
                try:
                    size = int(self.headers.get("Content-Length", "0"))
                    if not 0 < size <= MAX_RESULT:
                        raise ValueError()
                    data = json.loads(self.rfile.read(size))
                    if not isinstance(data, dict) or type(data.get("ok")) is not bool:
                        raise ValueError()
                except (ValueError, TypeError):
                    self.reply(400, {})
                    return
                with owner.lock:
                    entry = owner.pending.get(data.get("id"))
                    if not entry or entry["event"].is_set():
                        self.reply(409, {"error": "unknown_or_finished_command"})
                        return
                    entry["result"] = data
                    entry["event"].set()
                self.reply(200, {"accepted": True})

        try:
            self.server = ThreadingHTTPServer(("127.0.0.1", self.port), Handler)
        except OSError as exc:
            raise BridgeError("本機連接埠被占用，請確認沒有另一個工具正在執行。", "PORT_BUSY") from exc
        self.port = self.server.server_address[1]
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        return self

    def __exit__(self, *args):
        self.cancel_all()
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=2)

    # ---- 指令 ----

    def cancel_all(self) -> None:
        with self.lock:
            for entry in self.pending.values():
                if not entry["event"].is_set():
                    entry["result"] = {"ok": False, "code": "CANCELLED", "error": "cancelled"}
                    entry["event"].set()

    def command(self, op: str, timeout: float = 30, **arguments):
        command_id = secrets.token_hex(16)
        event = threading.Event()
        entry = {"event": event, "result": None}
        with self.lock:
            self.pending[command_id] = entry
        self.queue.put({"id": command_id, "op": op,
                        "expiresAt": int((time.time() + timeout) * 1000), **arguments})
        try:
            if not event.wait(timeout):
                # 逾時後先把 entry 標成已結束，晚到的 /result 會回 409
                with self.lock:
                    event.set()
                raise BridgeError("擴充功能回應逾時。", "TIMEOUT")
            data = entry["result"]
            if data is None:
                raise BridgeError("擴充功能回應逾時。", "TIMEOUT")
            if not data["ok"]:
                raise BridgeError(str(data.get("error", "")), str(data.get("code", "EXTENSION_ERROR")))
            return data.get("result")
        finally:
            with self.lock:
                self.pending.pop(command_id, None)
