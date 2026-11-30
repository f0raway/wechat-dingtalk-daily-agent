from __future__ import annotations

import base64
import json
import os
import secrets
import time
import uuid
import webbrowser
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any

import requests


DEFAULT_BASE_URL = "https://ilinkai.weixin.qq.com"
DEFAULT_BOT_TYPE = "3"
CHANNEL_VERSION = "2.4.3"
QR_LOGIN_TIMEOUT_SECONDS = 8 * 60


@dataclass(frozen=True)
class WeixinReply:
    text: str
    context_token: str = ""


@dataclass(frozen=True)
class WeixinAccount:
    account_id: str
    base_url: str
    token: str


@dataclass(frozen=True)
class WeixinLoginResult:
    account_id: str
    target_user_id: str
    base_url: str
    state_dir: str


@dataclass(frozen=True)
class WeixinBindResult:
    target_user_id: str
    context_token: str
    text: str


class OpenClawWeixinClient:
    def __init__(
        self,
        *,
        state_dir: str = "",
        account_id: str = "",
        target_user_id: str = "",
        context_token: str = "",
        base_url: str = "",
        token: str = "",
        bot_agent: str = "DailyReporter/0.1",
        timeout_seconds: int = 60,
    ) -> None:
        if not target_user_id.strip():
            raise ValueError("review.openclaw_target_user_id is required when review.mode=openclaw_weixin")
        account = _resolve_account(state_dir, account_id)
        self.account_id = account_id or account.account_id
        self.target_user_id = target_user_id
        self.context_token = context_token
        self.base_url = (base_url or account.base_url or DEFAULT_BASE_URL).rstrip("/")
        self.token = token or account.token
        self.bot_agent = bot_agent
        self.timeout_seconds = timeout_seconds
        self.cursor = ""
        self._started = False
        if not self.token:
            raise RuntimeError("OpenClaw Weixin token not found; run `daily-reporter weixin-login` first")

    def ensure_started(self) -> None:
        if self._started:
            return
        try:
            self.notify_start()
        except Exception:
            pass
        self._started = True

    def notify_start(self) -> None:
        self._post(
            "ilink/bot/msg/notifystart",
            {"base_info": self._base_info()},
            timeout=min(self.timeout_seconds, 10),
        )

    def notify_stop(self) -> None:
        self._post(
            "ilink/bot/msg/notifystop",
            {"base_info": self._base_info()},
            timeout=min(self.timeout_seconds, 10),
        )

    def send_text(self, text: str) -> None:
        self.ensure_started()
        msg = {
            "from_user_id": "",
            "to_user_id": self.target_user_id,
            "client_id": f"daily-reporter-{uuid.uuid4().hex}",
            "message_type": 2,
            "message_state": 2,
            "item_list": [{"type": 1, "text_item": {"text": text}}],
        }
        if self.context_token:
            msg["context_token"] = self.context_token
        body = {
            "msg": msg,
            "base_info": self._base_info(),
        }
        self._post("ilink/bot/sendmessage", body, timeout=self.timeout_seconds)

    def poll_reply(self) -> WeixinReply | None:
        self.ensure_started()
        body = {"get_updates_buf": self.cursor, "base_info": self._base_info()}
        data = self._post("ilink/bot/getupdates", body, timeout=self.timeout_seconds)
        self.cursor = str(data.get("get_updates_buf") or self.cursor)
        for message in data.get("msgs") or []:
            reply = self._message_to_reply(message)
            if reply:
                if reply.context_token:
                    self.context_token = reply.context_token
                return reply
        return None

    def _message_to_reply(self, message: dict[str, Any]) -> WeixinReply | None:
        if str(message.get("from_user_id") or "") != self.target_user_id:
            return None
        if message.get("message_type") not in (None, 1):
            return None
        texts: list[str] = []
        for item in message.get("item_list") or []:
            text = (item.get("text_item") or {}).get("text")
            if text:
                texts.append(str(text).strip())
        text = "\n".join(part for part in texts if part).strip()
        if not text:
            return None
        return WeixinReply(text=text, context_token=str(message.get("context_token") or ""))

    def _post(self, endpoint: str, body: dict[str, Any], *, timeout: int) -> dict[str, Any]:
        response = requests.post(
            f"{self.base_url}/{endpoint}",
            headers=self._headers(),
            json=body,
            timeout=timeout,
        )
        response.raise_for_status()
        data = response.json()
        ret = data.get("ret")
        if ret not in (None, 0):
            raise RuntimeError(f"OpenClaw Weixin API failed: ret={ret} errmsg={data.get('errmsg', '')}")
        return data

    def _headers(self) -> dict[str, str]:
        uin = base64.b64encode(str(secrets.randbits(32)).encode("utf-8")).decode("ascii")
        return {
            "Content-Type": "application/json",
            "iLink-App-Id": "bot",
            "iLink-App-ClientVersion": str((2 << 16) | (4 << 8) | 3),
            "AuthorizationType": "ilink_bot_token",
            "Authorization": f"Bearer {self.token}",
            "X-WECHAT-UIN": uin,
        }

    def _base_info(self) -> dict[str, str]:
        return {"channel_version": CHANNEL_VERSION, "bot_agent": self.bot_agent}


def _resolve_account(state_dir: str, account_id: str) -> WeixinAccount:
    account_data = _load_account_data(state_dir, account_id)
    return WeixinAccount(
        account_id=account_data.get("_account_id", account_id),
        base_url=str(account_data.get("baseUrl") or DEFAULT_BASE_URL),
        token=str(account_data.get("token") or ""),
    )


def _load_account_data(state_dir: str, account_id: str) -> dict[str, Any]:
    if account_id:
        return _read_account_file(_accounts_dir(state_dir) / f"{account_id}.json", account_id)
    indexed = _indexed_account_ids(state_dir)
    if len(indexed) == 1:
        return _read_account_file(_accounts_dir(state_dir) / f"{indexed[0]}.json", indexed[0])
    if len(indexed) > 1:
        raise RuntimeError("multiple OpenClaw Weixin accounts found; set review.openclaw_account_id")
    legacy = _state_dir(state_dir) / "credentials" / "openclaw-weixin" / "credentials.json"
    if legacy.exists():
        return _read_account_file(legacy, "")
    raise RuntimeError("OpenClaw Weixin account not found; run `daily-reporter weixin-login` first")


def _indexed_account_ids(state_dir: str) -> list[str]:
    index = _state_dir(state_dir) / "openclaw-weixin" / "accounts.json"
    if not index.exists():
        return []
    data = json.loads(index.read_text(encoding="utf-8"))
    return [item for item in data if isinstance(item, str) and item.strip()]


def _read_account_file(path: Path, account_id: str) -> dict[str, Any]:
    if not path.exists():
        raise RuntimeError(f"OpenClaw Weixin account file not found: {path}")
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise RuntimeError(f"OpenClaw Weixin account file is invalid: {path}")
    data["_account_id"] = account_id
    return data


def _accounts_dir(state_dir: str) -> Path:
    return _state_dir(state_dir) / "openclaw-weixin" / "accounts"


def _state_dir(state_dir: str) -> Path:
    configured = state_dir.strip() or os.getenv("OPENCLAW_STATE_DIR", "").strip() or os.getenv("CLAWDBOT_STATE_DIR", "").strip()
    return Path(configured).expanduser() if configured else Path.home() / ".openclaw"


def login_with_qr(
    *,
    state_dir: str = "",
    timeout_seconds: int = QR_LOGIN_TIMEOUT_SECONDS,
    bot_type: str = DEFAULT_BOT_TYPE,
    open_browser: bool = True,
    verbose: bool = True,
) -> WeixinLoginResult:
    qr = _fetch_qrcode(bot_type)
    qrcode = str(qr.get("qrcode") or "")
    qrcode_url = str(qr.get("qrcode_img_content") or "")
    if not qrcode or not qrcode_url:
        raise RuntimeError("微信二维码获取失败：服务端未返回 qrcode")
    if verbose:
        print("请用手机微信扫描二维码完成连接。")
        print(qrcode_url)
    if open_browser:
        _open_url(qrcode_url)

    deadline = time.time() + timeout_seconds
    polling_base_url = DEFAULT_BASE_URL
    verify_code = ""
    while time.time() < deadline:
        status = _poll_qrcode_status(polling_base_url, qrcode, verify_code)
        state = status.get("status")
        if state == "wait":
            if verbose:
                print(".", end="", flush=True)
        elif state == "scaned":
            if verbose:
                print("\n已扫码，等待手机确认。")
            verify_code = ""
        elif state == "need_verifycode":
            verify_code = input("\n请输入手机微信显示的数字，以继续连接：").strip()
            continue
        elif state == "scaned_but_redirect":
            redirect_host = str(status.get("redirect_host") or "")
            if redirect_host:
                polling_base_url = f"https://{redirect_host}"
        elif state == "binded_redirect":
            raise RuntimeError("该微信已连接过，但服务端没有返回新凭据；如需重登，请稍后重新扫码。")
        elif state == "expired":
            raise RuntimeError("二维码已过期，请重新运行 weixin-login。")
        elif state == "verify_code_blocked":
            raise RuntimeError("验证码多次错误，请稍后重新运行 weixin-login。")
        elif state == "confirmed":
            account_id = str(status.get("ilink_bot_id") or "")
            token = str(status.get("bot_token") or "")
            target_user_id = str(status.get("ilink_user_id") or "")
            base_url = str(status.get("baseurl") or polling_base_url or DEFAULT_BASE_URL)
            if not account_id or not token or not target_user_id:
                raise RuntimeError("微信扫码成功，但服务端返回的账号信息不完整。")
            normalized = _normalize_account_id(account_id)
            _save_account(state_dir, normalized, token=token, base_url=base_url, user_id=target_user_id)
            if verbose:
                print("\n微信连接完成。")
                print(f"account_id: {normalized}")
                print(f"target_user_id: {target_user_id}")
            return WeixinLoginResult(
                account_id=normalized,
                target_user_id=target_user_id,
                base_url=base_url,
                state_dir=str(_state_dir(state_dir)),
            )
        time.sleep(1)
    raise TimeoutError("微信扫码登录超时，请重新运行 weixin-login。")


def bind_conversation(
    *,
    state_dir: str = "",
    account_id: str = "",
    target_user_id: str = "",
    base_url: str = "",
    token: str = "",
    bot_agent: str = "DailyReporter/0.1",
    timeout_seconds: int = 180,
    verbose: bool = True,
) -> WeixinBindResult:
    if verbose:
        print("请现在在微信里给这个连接发一条消息，例如：绑定日报")
    client = OpenClawWeixinClient(
        state_dir=state_dir,
        account_id=account_id,
        target_user_id=target_user_id or "_pending_",
        base_url=base_url,
        token=token,
        bot_agent=bot_agent,
        timeout_seconds=35,
    )
    try:
        client.notify_start()
    except Exception as exc:
        if verbose:
            print(f"微信接收通知未确认，将继续尝试轮询: {exc}")
    deadline = time.time() + timeout_seconds
    while time.time() < deadline:
        data = client._post(
            "ilink/bot/getupdates",
            {"get_updates_buf": client.cursor, "base_info": client._base_info()},
            timeout=35,
        )
        client.cursor = str(data.get("get_updates_buf") or client.cursor)
        for message in data.get("msgs") or []:
            text = _message_text(message)
            sender = str(message.get("from_user_id") or "")
            context_token = str(message.get("context_token") or "")
            if not sender or not text:
                continue
            if target_user_id and sender != target_user_id:
                continue
            if not context_token:
                continue
            if verbose:
                print(f"收到绑定消息: {text}")
                print(f"target_user_id: {sender}")
            return WeixinBindResult(target_user_id=sender, context_token=context_token, text=text)
        if verbose:
            print(".", end="", flush=True)
        time.sleep(1)
    raise TimeoutError("等待微信绑定消息超时，请重新运行 weixin-bind。")


def _message_text(message: dict[str, Any]) -> str:
    texts: list[str] = []
    for item in message.get("item_list") or []:
        text = (item.get("text_item") or {}).get("text")
        if text:
            texts.append(str(text).strip())
    return "\n".join(part for part in texts if part).strip()


def _fetch_qrcode(bot_type: str) -> dict[str, Any]:
    response = requests.post(
        f"{DEFAULT_BASE_URL}/ilink/bot/get_bot_qrcode?bot_type={bot_type}",
        headers=_login_headers(with_auth=False),
        json={"local_token_list": []},
        timeout=30,
    )
    response.raise_for_status()
    return response.json()


def _poll_qrcode_status(base_url: str, qrcode: str, verify_code: str = "") -> dict[str, Any]:
    endpoint = f"{base_url.rstrip('/')}/ilink/bot/get_qrcode_status"
    params = {"qrcode": qrcode}
    if verify_code:
        params["verify_code"] = verify_code
    try:
        response = requests.get(endpoint, headers=_login_headers(with_auth=False), params=params, timeout=35)
        response.raise_for_status()
        return response.json()
    except requests.Timeout:
        return {"status": "wait"}


def _login_headers(*, with_auth: bool) -> dict[str, str]:
    uin = base64.b64encode(str(secrets.randbits(32)).encode("utf-8")).decode("ascii")
    headers = {
        "Content-Type": "application/json",
        "iLink-App-Id": "bot",
        "iLink-App-ClientVersion": str((2 << 16) | (4 << 8) | 3),
        "X-WECHAT-UIN": uin,
    }
    if with_auth:
        headers["AuthorizationType"] = "ilink_bot_token"
    return headers


def _save_account(state_dir: str, account_id: str, *, token: str, base_url: str, user_id: str) -> None:
    accounts_dir = _accounts_dir(state_dir)
    accounts_dir.mkdir(parents=True, exist_ok=True)
    account_path = accounts_dir / f"{account_id}.json"
    payload = {
        "token": token,
        "savedAt": datetime.now().astimezone().isoformat(timespec="seconds"),
        "baseUrl": base_url,
        "userId": user_id,
    }
    account_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    try:
        account_path.chmod(0o600)
    except OSError:
        pass
    _register_account_id(state_dir, account_id)


def _register_account_id(state_dir: str, account_id: str) -> None:
    index = _state_dir(state_dir) / "openclaw-weixin" / "accounts.json"
    index.parent.mkdir(parents=True, exist_ok=True)
    existing = _indexed_account_ids(state_dir)
    if account_id not in existing:
        existing.append(account_id)
    index.write_text(json.dumps(existing, ensure_ascii=False, indent=2), encoding="utf-8")


def _normalize_account_id(account_id: str) -> str:
    return account_id.strip().replace("@", "-").replace(".", "-")


def _open_url(url: str) -> None:
    try:
        webbrowser.open(url)
    except Exception:
        pass
