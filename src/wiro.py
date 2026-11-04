"""Wiro AI API 用戶端：送出生圖、查進度、下載成品。只用標準函式庫，不另裝套件。

📖 API 文件：https://wiro.ai/docs/（Run／Task/Detail／Task/Kill；併發上限錯誤 96、餘額不足 97）
金鑰只存本機 runtime/wiro.json（已 gitignore），不寫進設定檔與 log；log 也不記 URL 或回應內容。
"""
import hashlib
import hmac
import json
import time
import urllib.error
import urllib.request
import uuid
from pathlib import Path

from fsutil import atomic_write_bytes

BASE_URL = "https://api.wiro.ai/v1"
KEY_FILE = "wiro.json"

# 內建模型：參數與選項照各模型頁 llms.txt（2026-10-25 查）。select 參數做成下拉選單（第一個是預設），
# fixed 一律照送；max_refs＝參考圖上限（含底圖）。不在表內的模型 ID 也能填，只送 prompt＋參考圖。
_WATERMARK = ("watermark", ["false", "true"])
_RATIOS_45 = ["", "1:1", "2:3", "3:2", "3:4", "4:3", "4:5", "5:4", "16:9", "9:16", "21:9", "9:21"]
_RATIOS_5 = ["auto", "1:1", "2:3", "3:2", "3:4", "4:3", "16:9", "9:16", "21:9"]
_V45 = {"select": [("resolution", ["", "2k", "4k"]), ("aspectRatio", _RATIOS_45), _WATERMARK],
        "fixed": {"maxImages": "1"}, "max_refs": 14}
_V5_LITE = {"select": [("resolution", ["auto", "2k", "3k"]), ("aspectRatio", _RATIOS_5), _WATERMARK],
            "fixed": {"maxImages": "1"}, "max_refs": 14}
MODELS = {
    "bytedance/seedream-v4": {
        "select": [("size", ["2048x2048", "2304x1728", "1728x2304", "2560x1440", "1440x2560",
                             "2496x1664", "1664x2496", "3024x1296"]), _WATERMARK],
        "fixed": {"maxImages": "1"}, "max_refs": 14},
    "bytedance/seedream-v4-5": _V45,
    "bytedance/seedream-v4-5-uncensored": _V45,
    "bytedance/seedream-v5-lite": _V5_LITE,
    "bytedance/seedream-v5-lite-uncensored": _V5_LITE,
    "bytedance/seedream-v5-pro": {
        "select": [("resolution", ["1k", "2k"]), ("aspectRatio", _RATIOS_5), ("outputFormat", ["png", "jpeg"]),
                   _WATERMARK], "fixed": {}, "max_refs": 10},
    "bytedance/seedream-v5-pro-uncensored": {
        "select": [("resolution", ["1k", "2k"]), ("aspectRatio", [r for r in _RATIOS_5 if r != "auto"]),
                   ("outputFormat", ["png", "jpeg"]), _WATERMARK], "fixed": {}, "max_refs": 10},
}
DEFAULT_MODEL = "bytedance/seedream-v4"


def model_params(model: str, chosen: dict | None = None) -> dict:
    """要送出的參數：內建模型的選項（沒選或選項不合法就用預設）＋固定值；自訂模型回空。"""
    spec = MODELS.get(model)
    if spec is None:
        return {}
    chosen = chosen or {}
    params = {name: (chosen.get(name) if chosen.get(name) in options else options[0])
              for name, options in spec["select"]}
    return {**params, **spec["fixed"]}


def max_refs(model: str) -> int | None:
    spec = MODELS.get(model)
    return spec["max_refs"] if spec else None
HTTP_TIMEOUT = 120  # 上傳多張參考圖要時間
FINAL_STATUSES = ("task_postprocess_end", "task_cancel")
REFUSE_HINTS = ("moderation", "safety", "policy", "content_policy", "nsfw", "blocked", "rejected")
REPLY_LIMIT = 300


class WiroError(Exception):
    """code：AUTH / CONCURRENCY / BALANCE / RATE / NETWORK / HTTP / API / BAD_RESPONSE。

    str(e) 只放 code 與 HTTP status，不放回應內容（可能含網址）。
    """

    def __init__(self, code: str, status: int | None = None):
        super().__init__(code if status is None else f"{code} HTTP {status}")
        self.code = code
        self.status = status


# ---- 金鑰 ----

def load_keys(runtime_dir) -> tuple[str, str]:
    """(api_key, api_secret)；secret 只有 project 設成簽章驗證才需要。"""
    try:
        data = json.loads((Path(runtime_dir) / KEY_FILE).read_text(encoding="utf-8"))
        return str(data.get("api_key") or "").strip(), str(data.get("api_secret") or "").strip()
    except (OSError, ValueError, AttributeError):
        return "", ""


def save_keys(runtime_dir, api_key: str, api_secret: str = "") -> None:
    d = Path(runtime_dir)
    d.mkdir(parents=True, exist_ok=True)
    data = {"api_key": api_key.strip(), "api_secret": api_secret.strip()}
    atomic_write_bytes(d / KEY_FILE, json.dumps(data).encode("utf-8"))


# ---- HTTP ----

def _multipart(fields: dict, files: list) -> tuple[bytes, str]:
    """files：[(欄位名, 檔名, mime, bytes)]；同一欄位可重複（多張參考圖都放 inputImage）。"""
    boundary = "----gip" + uuid.uuid4().hex
    parts = []
    for name, value in fields.items():
        parts.append(f'--{boundary}\r\nContent-Disposition: form-data; name="{name}"\r\n\r\n{value}\r\n'
                     .encode("utf-8"))
    for name, filename, mime, data in files:
        safe = filename.replace('"', "_")
        parts.append(f'--{boundary}\r\nContent-Disposition: form-data; name="{name}"; filename="{safe}"\r\n'
                     f"Content-Type: {mime}\r\n\r\n".encode("utf-8") + data + b"\r\n")
    parts.append(f"--{boundary}--\r\n".encode("utf-8"))
    return b"".join(parts), f"multipart/form-data; boundary={boundary}"


def _error_code(errors) -> str:
    text = json.dumps(errors, ensure_ascii=False)
    for code, name in (("96", "CONCURRENCY"), ("97", "BALANCE")):
        if f'"code": {code}' in text or f'"code": "{code}"' in text:
            return name
    lowered = text.lower()
    if "concurrent" in lowered:
        return "CONCURRENCY"
    if "insufficient" in lowered or "balance" in lowered:
        return "BALANCE"
    return "API"


class WiroClient:
    def __init__(self, api_key: str, model: str = DEFAULT_MODEL, params: dict | None = None,
                 api_secret: str = "", urlopen=urllib.request.urlopen, clock=time.time):
        self.api_key = api_key.strip()
        self.api_secret = api_secret.strip()
        self.model = model.strip().strip("/")
        self.params = dict(params or {})
        self._urlopen = urlopen
        self._clock = clock

    def _auth_headers(self) -> dict:
        headers = {"x-api-key": self.api_key}
        if self.api_secret:  # 簽章驗證：HMAC-SHA256(key=API_KEY, message=API_SECRET + NONCE)
            nonce = str(int(self._clock()))
            headers["x-nonce"] = nonce
            headers["x-signature"] = hmac.new(self.api_key.encode("utf-8"),
                                              (self.api_secret + nonce).encode("utf-8"),
                                              hashlib.sha256).hexdigest()
        return headers

    def _open(self, req) -> bytes:
        try:
            with self._urlopen(req, timeout=HTTP_TIMEOUT) as resp:
                return resp.read()
        except urllib.error.HTTPError as e:
            if e.code in (401, 403):
                raise WiroError("AUTH", e.code) from None
            if e.code == 429:
                raise WiroError("RATE", e.code) from None
            try:  # 96／97 有可能用 4xx 回，內容照樣解析
                body = json.loads(e.read() or b"{}")
            except (ValueError, OSError):
                body = {}
            code = _error_code(body.get("errors")) if isinstance(body, dict) and body.get("errors") else "HTTP"
            raise WiroError(code if code != "API" else "HTTP", e.code) from None
        except (urllib.error.URLError, OSError):
            raise WiroError("NETWORK") from None

    def _post(self, path: str, body: bytes, content_type: str) -> dict:
        req = urllib.request.Request(BASE_URL + path, data=body, method="POST",
                                     headers={**self._auth_headers(), "Content-Type": content_type})
        try:
            data = json.loads(self._open(req))
        except ValueError:
            raise WiroError("BAD_RESPONSE") from None
        if not isinstance(data, dict):
            raise WiroError("BAD_RESPONSE")
        if data.get("result") is False or data.get("errors"):
            raise WiroError(_error_code(data.get("errors")))
        return data

    def _post_json(self, path: str, payload: dict) -> dict:
        return self._post(path, json.dumps(payload).encode("utf-8"), "application/json")

    def run(self, prompt: str, images: list) -> str:
        """images：[(檔名, mime, bytes)]，順序同網頁版上傳（底圖在前、人物參考圖在後）。回傳 taskid。"""
        fields = {"prompt": prompt, **self.params}
        body, ctype = _multipart(fields, [("inputImage", n, m, d) for n, m, d in images])
        data = self._post(f"/Run/{self.model}", body, ctype)
        task_id = data.get("taskid")
        if not task_id:
            raise WiroError("BAD_RESPONSE")
        return str(task_id)

    def detail(self, task_id: str) -> dict:
        data = self._post_json("/Task/Detail", {"taskid": task_id})
        tasks = data.get("tasklist") or []
        if not tasks or not isinstance(tasks[0], dict):
            raise WiroError("BAD_RESPONSE")
        return tasks[0]

    def kill(self, task_id: str) -> None:
        """逾時或關閉時盡量停掉還在跑的任務（失敗不收費，但跑完就會收）；失敗不影響主流程。"""
        try:
            self._post_json("/Task/Kill", {"taskid": task_id})
        except WiroError:
            pass

    def balance(self) -> float | None:
        """錢包餘額（USD）。Wallet/List 的回傳格式文件沒寫，找名字含 balance 的數字欄位；找不到回 None。"""
        data = self._post_json("/Wallet/List", {})
        return _find_number(data, ("balance", "amount"))

    def download(self, url: str) -> bytes:
        # 成品放在 CDN，不帶金鑰，避免金鑰送到 API 以外的主機
        if not url.startswith("https://"):
            raise WiroError("BAD_RESPONSE")
        return self._open(urllib.request.Request(url, method="GET"))


def _find_number(obj, names):
    if isinstance(obj, dict):
        for k, v in obj.items():
            if any(n in str(k).lower() for n in names) and not isinstance(v, (dict, list, bool)):
                try:
                    return float(v)
                except (TypeError, ValueError):
                    pass
        values = obj.values()
    elif isinstance(obj, list):
        values = obj
    else:
        return None
    for v in values:
        found = _find_number(v, names)
        if found is not None:
            return found
    return None


# ---- 任務結果判讀 ----

def task_cost(task: dict) -> float:
    """這張實扣金額；chargedcost 剛跑完可能還是 null，就先用定價 totalcost。"""
    for key in ("chargedcost", "totalcost"):
        try:
            return float(task.get(key))
        except (TypeError, ValueError):
            continue
    return 0.0


def task_outcome(task: dict) -> tuple[str, object]:
    """('running', None) / ('image', [url…]) / ('no_image'|'refused'|'error', 錯誤節錄)。

    跑完的判斷看 task_postprocess_end（task_end 之後還有後處理），成功看 pexit == "0"；
    task_error 不是終點，可能會被重排，所以繼續等。
    """
    status = str(task.get("status") or "")
    if status not in FINAL_STATUSES:
        return "running", None
    detail = " ".join(str(task.get("debugerror") or "").split())[:REPLY_LIMIT]
    if status == "task_cancel":
        return "error", detail or "task cancelled"
    if str(task.get("pexit")) != "0":
        if any(k in detail.lower() for k in REFUSE_HINTS):
            return "refused", detail
        return "error", detail
    urls = [o.get("url") for o in task.get("outputs") or []
            if isinstance(o, dict) and str(o.get("url") or "").startswith("https://")]
    if not urls:
        return "no_image", " ".join(str(task.get("debugoutput") or "").split())[:REPLY_LIMIT]
    return "image", urls
