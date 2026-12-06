from __future__ import annotations

import base64
import ctypes
import hashlib
import json
import os
import secrets
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from pathlib import Path


PLATFORMS = {"youtube", "tiktok"}
SCOPES = {
    "youtube": {"https://www.googleapis.com/auth/youtube.upload", "https://www.googleapis.com/auth/youtube.readonly"},
    "tiktok": {"user.info.basic", "video.publish"},
}
TOKEN_URL = {"youtube": "https://oauth2.googleapis.com/token", "tiktok": "https://open.tiktokapis.com/v2/oauth/token/"}


class SocialError(ValueError):
    pass


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def request(method: str, url: str, *, token: str = "", body: dict | bytes | None = None,
            form: dict | None = None, headers: dict | None = None) -> tuple[int, dict, dict]:
    if urllib.parse.urlsplit(url).scheme != "https":
        raise SocialError("Koneksi platform wajib menggunakan HTTPS.")
    outgoing = dict(headers or {})
    if token:
        outgoing["Authorization"] = f"Bearer {token}"
    if form is not None:
        data = urllib.parse.urlencode(form).encode()
        outgoing["Content-Type"] = "application/x-www-form-urlencoded"
    elif isinstance(body, dict):
        data = json.dumps(body, ensure_ascii=False).encode()
        outgoing["Content-Type"] = "application/json; charset=UTF-8"
    else:
        data = body
    req = urllib.request.Request(url, data=data, headers=outgoing, method=method)
    try:
        response = urllib.request.build_opener(_NoRedirect).open(req, timeout=90)
    except urllib.error.HTTPError as exc:
        response = exc
    except (OSError, urllib.error.URLError, TimeoutError) as exc:
        raise SocialError("Koneksi platform terputus. Periksa status unggahan sebelum mencoba lagi.") from exc
    with response:
        raw = response.read(2 * 1024 * 1024)
        try:
            payload = json.loads(raw) if raw else {}
        except (ValueError, UnicodeDecodeError):
            payload = {}
        if not isinstance(payload, dict):
            raise SocialError("Respons platform tidak valid.")
        if response.status >= 400 or payload.get("error") and payload["error"] != {"code": "ok"}:
            error = payload.get("error", {})
            code = error.get("code", "") if isinstance(error, dict) else error
            if isinstance(error, dict) and error.get("code") == "ok" and response.status < 400:
                return response.status, dict(response.headers), payload
            if isinstance(error, dict) and error.get("errors"):
                code = error["errors"][0].get("reason", code)
            # Never propagate platform messages: they can contain OAuth codes or upload URLs.
            safe_code = str(code) if str(code).replace("_", "").replace("-", "").isalnum() else "api_error"
            raise SocialError(f"Platform menolak permintaan ({response.status}: {safe_code}). Periksa izin akun dan konfigurasi aplikasi.")
        return response.status, dict(response.headers), payload


def _dpapi(data: bytes, decrypt: bool = False) -> bytes:
    class Blob(ctypes.Structure):
        _fields_ = [("size", ctypes.c_ulong), ("data", ctypes.POINTER(ctypes.c_ubyte))]

    buffer = ctypes.create_string_buffer(data)
    source = Blob(len(data), ctypes.cast(buffer, ctypes.POINTER(ctypes.c_ubyte)))
    target = Blob()
    api = ctypes.windll.crypt32.CryptUnprotectData if decrypt else ctypes.windll.crypt32.CryptProtectData
    api.argtypes = [ctypes.POINTER(Blob), ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_ulong, ctypes.POINTER(Blob)]
    api.restype = ctypes.c_int
    if not api(ctypes.byref(source), None, None, None, None, 1, ctypes.byref(target)):
        raise SocialError("Penyimpanan kredensial Windows gagal. Akun belum disimpan.")
    try:
        return ctypes.string_at(target.data, target.size)
    finally:
        free = ctypes.windll.kernel32.LocalFree
        free.argtypes = [ctypes.c_void_p]
        free.restype = ctypes.c_void_p
        free(target.data)


def validate_upload_url(url: str, platform: str) -> str:
    parsed = urllib.parse.urlsplit(url)
    root = "googleapis.com" if platform == "youtube" else "tiktokapis.com"
    if parsed.scheme != "https" or not parsed.hostname or not (parsed.hostname == root or parsed.hostname.endswith("." + root)) or parsed.username or parsed.password or parsed.fragment:
        raise SocialError("Alamat unggahan dari platform tidak valid.")
    return url


class SocialService:
    def __init__(self, data_dir: Path, port: int = 8788):
        self.path = data_dir / "secrets" / "social.bin"
        self.port = port
        self.lock = threading.RLock()
        self.sessions: dict[str, dict] = {}
        self.state = {"apps": {}, "accounts": {}, "receipts": {}}
        if self.path.is_file():
            raw = self.path.read_bytes()
            try:
                if raw.startswith(b"DPAPI\n"):
                    if os.name != "nt":
                        raise SocialError("Kredensial ini terikat ke pengguna Windows yang menyimpannya.")
                    raw = _dpapi(raw[6:], decrypt=True)
                elif raw.startswith(b"LOCAL\n"):
                    raw = raw[6:]
                else:
                    raise SocialError("Format penyimpanan akun tidak valid.")
                self.state = json.loads(raw)
                self.state.setdefault("receipts", {})
            except (OSError, ValueError) as exc:
                raise SocialError("Kredensial akun tidak dapat dibaca. Pulihkan file akun sebelum melanjutkan.") from exc

    def _save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        raw = json.dumps(self.state, ensure_ascii=False).encode()
        raw = b"DPAPI\n" + _dpapi(raw) if os.name == "nt" else b"LOCAL\n" + raw
        temporary = self.path.with_suffix(".tmp")
        descriptor = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(descriptor, "wb") as stream:
            stream.write(raw)
            stream.flush()
            os.fsync(stream.fileno())
        os.chmod(temporary, 0o600)
        temporary.replace(self.path)

    def redirect_uri(self, platform: str) -> str:
        return f"http://127.0.0.1:{self.port}/api/social/callback/{platform}"

    def public(self) -> dict:
        with self.lock:
            return {
                "apps": {platform: {
                    "clientId": self.state["apps"].get(platform, {}).get("clientId", ""),
                    "hasSecret": bool(self.state["apps"].get(platform, {}).get("clientSecret")),
                    "publicPostingApproved": self.state["apps"].get(platform, {}).get("publicPostingApproved", False),
                    "configured": bool(self.state["apps"].get(platform, {}).get("clientId")) and (platform == "youtube" or bool(self.state["apps"].get(platform, {}).get("clientSecret"))),
                    "redirectUri": self.redirect_uri(platform),
                } for platform in sorted(PLATFORMS)},
                "accounts": [{key: account[key] for key in ("id", "platform", "name", "handle", "connectedAt")}
                             for account in self.state["accounts"].values()],
                "storage": "Windows DPAPI" if os.name == "nt" else "Local file (0600)",
            }

    def save_app(self, platform: str, payload: dict) -> dict:
        if platform not in PLATFORMS:
            raise SocialError("Platform tidak dikenal.")
        client = payload.get("clientId", "")
        secret = payload.get("clientSecret", "")
        approved = payload.get("publicPostingApproved", False)
        if not isinstance(client, str) or not client.strip() or len(client) > 300 or any(char.isspace() for char in client.strip()):
            raise SocialError("Isi Client ID / Client key yang valid.")
        if not isinstance(secret, str) or len(secret) > 500 or not isinstance(approved, bool):
            raise SocialError("Pengaturan koneksi tidak valid.")
        with self.lock:
            previous = self.state["apps"].get(platform, {})
            if previous.get("clientId") not in {None, client.strip()} and any(item["platform"] == platform for item in self.state["accounts"].values()):
                raise SocialError("Putuskan akun platform ini sebelum mengganti Client ID.")
            retained = previous.get("clientSecret", "") if previous.get("clientId") == client.strip() else ""
            app = {"clientId": client.strip(), "clientSecret": secret.strip() or retained, "publicPostingApproved": approved}
            if platform == "tiktok" and not app["clientSecret"]:
                raise SocialError("Client secret TikTok wajib diisi.")
            self.state["apps"][platform] = app
            self._save()
            return self.public()

    def authorize(self, platform: str) -> dict:
        with self.lock:
            app = self.state["apps"].get(platform)
            if platform not in PLATFORMS or not app or not self.public()["apps"][platform]["configured"]:
                raise SocialError("Simpan konfigurasi aplikasi terlebih dahulu.")
            state, verifier = secrets.token_urlsafe(32), secrets.token_urlsafe(48)
            digest = hashlib.sha256(verifier.encode()).digest()
            challenge = base64.urlsafe_b64encode(digest).rstrip(b"=").decode() if platform == "youtube" else digest.hex()
            self.sessions = {key: item for key, item in self.sessions.items() if item["expires"] > time.time()}
            self.sessions[state] = {"platform": platform, "verifier": verifier, "expires": time.time() + 600, "clientId": app["clientId"]}
            params = {
                "client_id" if platform == "youtube" else "client_key": app["clientId"],
                "redirect_uri": self.redirect_uri(platform), "response_type": "code", "state": state,
                "scope": (" " if platform == "youtube" else ",").join(sorted(SCOPES[platform])),
                "code_challenge": challenge, "code_challenge_method": "S256",
            }
            if platform == "youtube":
                params.update({"access_type": "offline", "prompt": "consent"})
            base = "https://accounts.google.com/o/oauth2/v2/auth" if platform == "youtube" else "https://www.tiktok.com/v2/auth/authorize/"
            return {"url": base + "?" + urllib.parse.urlencode(params)}

    def callback(self, platform: str, params: dict[str, list[str]]) -> dict:
        state = params.get("state", [""])[0]
        with self.lock:
            session = self.sessions.get(state)
            if not session or session["platform"] != platform or session["expires"] <= time.time():
                raise SocialError("Sesi login tidak valid atau sudah kedaluwarsa. Mulai Hubungkan akun lagi.")
            del self.sessions[state]
            if params.get("error") or not params.get("code", [""])[0]:
                raise SocialError("Izin akun belum diberikan. Hubungkan akun kembali jika ingin melanjutkan.")
            app = self.state["apps"][platform]
            if app["clientId"] != session["clientId"]:
                raise SocialError("Konfigurasi berubah selama login. Mulai login kembali.")
            form = {"grant_type": "authorization_code", "code": params["code"][0], "redirect_uri": self.redirect_uri(platform),
                    "client_id" if platform == "youtube" else "client_key": app["clientId"], "code_verifier": session["verifier"]}
            if app.get("clientSecret"):
                form["client_secret"] = app["clientSecret"]
            _, _, token = request("POST", TOKEN_URL[platform], form=form)
            scopes = set(str(token.get("scope", "")).replace(",", " ").split())
            if not SCOPES[platform].issubset(scopes) or not token.get("access_token") or not token.get("refresh_token"):
                raise SocialError("Izin upload, identitas akun, atau akses offline belum lengkap. Hubungkan kembali dan izinkan semua akses yang diminta.")
            if platform == "youtube":
                _, _, profile = request("GET", "https://www.googleapis.com/youtube/v3/channels?part=snippet&mine=true", token=token["access_token"])
                items = profile.get("items", [])
                if len(items) != 1:
                    raise SocialError("Pilih satu channel YouTube saat login; akun harus memiliki channel.")
                identity = items[0]
                remote, name, handle = identity["id"], identity["snippet"]["title"], identity["snippet"].get("customUrl", "")
            else:
                _, _, profile = request("POST", "https://open.tiktokapis.com/v2/post/publish/creator_info/query/", token=token["access_token"], body={})
                identity = profile["data"]
                remote, name, handle = token["open_id"], identity["creator_nickname"], "@" + identity["creator_username"].lstrip("@")
            existing = next((item for item in self.state["accounts"].values() if item["platform"] == platform and item["remoteId"] == remote), None)
            account_id = existing["id"] if existing else str(uuid.uuid4())
            self.state["accounts"][account_id] = {"id": account_id, "platform": platform, "remoteId": remote,
                "name": name, "handle": handle, "connectedAt": time.time(), "token": token,
                "expiresAt": time.time() + int(token.get("expires_in", 3600))}
            self._save()
            return self.public()

    def account(self, account_id: str) -> dict:
        with self.lock:
            account = self.state["accounts"].get(account_id)
            if not account:
                raise SocialError("Akun sudah terputus. Hubungkan akun dan buat jadwal baru.")
            return dict(account)

    def save_receipt(self, record_id: str, url: str) -> None:
        with self.lock:
            self.state["receipts"][record_id] = url
            self._save()

    def receipt(self, record_id: str) -> str:
        with self.lock:
            return self.state["receipts"].get(record_id, "")

    def access(self, account_id: str) -> str:
        with self.lock:
            account = self.account(account_id)
            if account["expiresAt"] > time.time() + 120:
                return account["token"]["access_token"]
            platform = account["platform"]
            app = self.state["apps"][platform]
            form = {"grant_type": "refresh_token", "refresh_token": account["token"]["refresh_token"],
                    "client_id" if platform == "youtube" else "client_key": app["clientId"]}
            if app.get("clientSecret"):
                form["client_secret"] = app["clientSecret"]
            _, _, token = request("POST", TOKEN_URL[platform], form=form)
            if not token.get("access_token"):
                raise SocialError("Sesi akun habis. Hubungkan akun kembali.")
            if token.get("scope") and not SCOPES[platform].issubset(set(token["scope"].replace(",", " ").split())):
                raise SocialError("Izin akun berubah. Hubungkan kembali sebelum posting.")
            if platform == "tiktok" and token.get("open_id") != account["remoteId"]:
                raise SocialError("Identitas akun berubah. Hubungkan akun kembali.")
            account["token"] = {**account["token"], **token}
            account["expiresAt"] = time.time() + int(token.get("expires_in", 3600))
            self.state["accounts"][account_id] = account
            self._save()
            return account["token"]["access_token"]

    def creator(self, account_id: str) -> dict:
        account = self.account(account_id)
        token = self.access(account_id)
        approved = self.public()["apps"][account["platform"]]["publicPostingApproved"]
        if account["platform"] == "youtube":
            _, _, response = request("GET", "https://www.googleapis.com/youtube/v3/channels?part=snippet&mine=true", token=token)
            if not any(item["id"] == account["remoteId"] for item in response.get("items", [])):
                raise SocialError("Channel tujuan tidak cocok dengan sesi login. Hubungkan kembali.")
            return {"nickname": account["name"], "privacyOptions": ["private", "unlisted", "public"] if approved else ["private"], "maxDuration": 180}
        _, _, response = request("POST", "https://open.tiktokapis.com/v2/post/publish/creator_info/query/", token=token, body={})
        info = response["data"]
        if not approved and "PUBLIC_TO_EVERYONE" in info["privacy_level_options"]:
            raise SocialError("Aplikasi TikTok belum diaudit. Atur akun menjadi privat di TikTok terlebih dahulu untuk pengujian API.")
        return {"nickname": info["creator_nickname"], "privacyOptions": info["privacy_level_options"] if approved else [value for value in info["privacy_level_options"] if value == "SELF_ONLY"],
                "maxDuration": info["max_video_post_duration_sec"], "commentDisabled": info["comment_disabled"], "duetDisabled": info["duet_disabled"], "stitchDisabled": info["stitch_disabled"]}

    def disconnect(self, account_id: str) -> dict:
        with self.lock:
            account = self.account(account_id)
            platform = account["platform"]
            if platform == "youtube":
                request("POST", "https://oauth2.googleapis.com/revoke", form={"token": account["token"]["refresh_token"]})
            else:
                token = self.access(account_id)
                app = self.state["apps"][platform]
                request("POST", "https://open.tiktokapis.com/v2/oauth/revoke/", form={"client_key": app["clientId"], "client_secret": app["clientSecret"], "token": token})
            del self.state["accounts"][account_id]
            self._save()
            return self.public()
