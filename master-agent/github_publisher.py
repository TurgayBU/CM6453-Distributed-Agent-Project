"""
Üretilen projeyi kullanıcının kendi GitHub hesabına gönderir.

Giriş: GitHub "device flow". Panel kısa bir kod gösterir, kullanıcı
github.com/login/device sayfasında kodu girip izin verir. Client secret kullanılmaz.

Token:
- Yalnızca bu süreçte (sunucunun belleğinde) tutulur; tarayıcıya, veritabanına,
  repoya ya da log'lara yazılmaz.
- "Beni hatırla" seçilirse ~/.cm6453/github.json dosyasına, yalnızca kullanıcının
  okuyabileceği izinle (0600) yazılır. Çıkış yapınca silinir.
- GitHub uygulamasında "Expire user access tokens" açık: token 8 saatte biter,
  sonra kullanıcı yeniden giriş yapar.

Repo kuralları (kullanıcının mevcut repolarına asla dokunulmaz):
1. Her yapım için YENİ repo açılır. Yazma yalnızca "repo oluştur" cevabındaki repoya
   yapılır ve o repo github_repos tablosuna "biz açtık" diye kaydedilir. Kayıtlı
   olmayan bir repoya yazma isteği reddedilir (_assert_ours).
2. Ad çakışırsa (422) sonuna -2, -3 ... eklenir; var olan repo silinmez, üzerine yazılmaz.
3. Repolar "cm6453-" ile başlar, açıklama ve "cm6453-generated" etiketi taşır.
4. Aynı yapım tekrar gönderilirse yeni repo açılmaz, aynı repoya yeni commit gider.
"""
import json
import os
import re
import threading
import time
import unicodedata
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable, Optional

import requests

from shared import config

GITHUB_WEB = "https://github.com"
GITHUB_API = "https://api.github.com"
TOKEN_FILE = Path.home() / ".cm6453" / "github.json"
API_HEADERS = {"Accept": "application/vnd.github+json", "X-GitHub-Api-Version": "2022-11-28"}

TR_MAP = str.maketrans("çğıöşüÇĞİÖŞÜâîû", "cgiosuCGIOSUaiu")


class GitHubError(Exception):
    def __init__(self, message: str, status: int = 400) -> None:
        super().__init__(message)
        self.status = status


def repo_slug(text: str, prefix: str = config.GITHUB_REPO_PREFIX, max_len: int = 60) -> str:
    """Gereksinimden repo adı: "Online kütüphane sistemi: ..." -> cm6453-online-kutuphane-sistemi."""
    text = (text or "").translate(TR_MAP)
    text = unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode()
    first = re.split(r"[:.\n]", text, maxsplit=1)[0]
    words = re.findall(r"[a-z0-9]+", first.lower())[:6]
    slug = "-".join(words) or "proje"
    return (prefix + slug)[:max_len].rstrip("-")


def ensure_table(conn) -> None:
    conn.execute("""CREATE TABLE IF NOT EXISTS github_repos (
        requirement_id INTEGER PRIMARY KEY REFERENCES requirements(id) ON DELETE CASCADE,
        owner TEXT NOT NULL,
        full_name TEXT NOT NULL,
        html_url TEXT NOT NULL,
        default_branch TEXT NOT NULL,
        last_commit_sha TEXT,
        last_commit_url TEXT,
        created_at TEXT NOT NULL,
        updated_at TEXT NOT NULL)""")


def repo_record(conn, requirement_id: int) -> Optional[dict]:
    ensure_table(conn)
    row = conn.execute("SELECT owner, full_name, html_url, default_branch, last_commit_sha, "
                       "last_commit_url, updated_at FROM github_repos WHERE requirement_id = ?",
                       (requirement_id,)).fetchone()
    if row is None:
        return None
    keys = ("owner", "full_name", "html_url", "default_branch", "last_commit_sha",
            "last_commit_url", "updated_at")
    return dict(zip(keys, row))


class GitHubSession:
    """Panelin GitHub oturumu. Bir panel = bir kullanıcı."""

    def __init__(self, client_id: str = config.GITHUB_CLIENT_ID, scope: str = config.GITHUB_SCOPE,
                 web_url: str = GITHUB_WEB, api_url: str = GITHUB_API,
                 token_file: Optional[Path] = TOKEN_FILE,
                 sleep: Callable[[float], None] = time.sleep) -> None:
        self.client_id, self.scope = client_id, scope
        self.web_url, self.api_url = web_url.rstrip("/"), api_url.rstrip("/")
        self.token_file = token_file
        self._sleep = sleep
        self._lock = threading.Lock()
        self._token: Optional[str] = None
        self._expires_at: Optional[float] = None
        self.user: Optional[dict] = None
        self.pending: Optional[dict] = None   # device flow sürerken: kullanıcı kodu vb.
        self.error: Optional[str] = None
        self._remember = False
        self._poll_id = 0
        self._http = requests.Session()
        self._load_saved()

    # ---------- token saklama ----------
    def _load_saved(self) -> None:
        if not self.token_file or not self.token_file.exists():
            return
        try:
            data = json.loads(self.token_file.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return
        expires = data.get("expires_at")
        if not data.get("token") or (expires and expires <= time.time() + 60):
            self._delete_saved()
            return
        self._token, self._expires_at, self._remember = data["token"], expires, True
        try:
            self.user = self._fetch_user()
        except GitHubError:
            self._forget()

    def _save(self) -> None:
        if not self.token_file:
            return
        self.token_file.parent.mkdir(parents=True, exist_ok=True)
        try:
            os.chmod(self.token_file.parent, 0o700)
        except OSError:
            pass
        payload = json.dumps({"token": self._token, "expires_at": self._expires_at,
                              "login": (self.user or {}).get("login")})
        fd = os.open(self.token_file, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(payload)
        try:
            os.chmod(self.token_file, 0o600)
        except OSError:
            pass

    def _delete_saved(self) -> None:
        if self.token_file:
            try:
                self.token_file.unlink()
            except OSError:
                pass

    def _forget(self, reason: Optional[str] = None) -> None:
        self._token, self._expires_at, self.user = None, None, None
        self._delete_saved()
        if reason:
            self.error = reason

    # ---------- durum ----------
    @property
    def logged_in(self) -> bool:
        if self._token and self._expires_at and self._expires_at <= time.time():
            self._forget("Oturum süresi doldu, yeniden giriş yapın.")
        return self._token is not None

    def status(self) -> dict:
        logged_in = self.logged_in
        pending = None
        if self.pending:
            if self.pending["expires_at"] <= time.time():
                self.pending, self.error = None, "Kodun süresi doldu, yeniden deneyin."
            else:
                pending = {k: self.pending[k] for k in ("user_code", "verification_uri", "expires_at")}
        return {
            "configured": bool(self.client_id),
            "logged_in": logged_in,
            "login": (self.user or {}).get("login") if logged_in else None,
            "name": (self.user or {}).get("name") if logged_in else None,
            "avatar_url": (self.user or {}).get("avatar_url") if logged_in else None,
            "expires_at": self._expires_at if logged_in else None,
            "remembered": self._remember and logged_in,
            "scope": self.scope,
            "pending": pending,
            "error": self.error,
        }

    # ---------- device flow ----------
    def start_login(self, remember: bool = False) -> dict:
        if not self.client_id:
            raise GitHubError("GitHub Client ID tanımlı değil (shared/config.py → GITHUB_CLIENT_ID).")
        r = self._http.post(f"{self.web_url}/login/device/code",
                            data={"client_id": self.client_id, "scope": self.scope},
                            headers={"Accept": "application/json"}, timeout=15)
        data = self._json(r)
        if "device_code" not in data:
            raise GitHubError(f"GitHub giriş kodu vermedi: {data.get('error_description') or data}", 502)
        with self._lock:
            self._poll_id += 1
            poll_id = self._poll_id
            self._remember = bool(remember)
            self.error = None
            self.pending = {
                "user_code": data["user_code"],
                "verification_uri": data.get("verification_uri", f"{self.web_url}/login/device"),
                "expires_at": time.time() + int(data.get("expires_in", 900)),
            }
        threading.Thread(target=self._poll, args=(poll_id, data["device_code"],
                                                  int(data.get("interval", 5))), daemon=True).start()
        return self.status()

    def cancel_login(self) -> None:
        with self._lock:
            self._poll_id += 1
            self.pending = None

    def _poll(self, poll_id: int, device_code: str, interval: int) -> None:
        while True:
            self._sleep(interval)
            with self._lock:
                if poll_id != self._poll_id or not self.pending:
                    return  # iptal edildi ya da yeni giriş başladı
                if self.pending["expires_at"] <= time.time():
                    self.pending, self.error = None, "Kodun süresi doldu, yeniden deneyin."
                    return
            try:
                r = self._http.post(f"{self.web_url}/login/oauth/access_token", data={
                    "client_id": self.client_id, "device_code": device_code,
                    "grant_type": "urn:ietf:params:oauth:grant-type:device_code"},
                    headers={"Accept": "application/json"}, timeout=15)
                data = r.json()
            except (requests.RequestException, ValueError):
                continue  # ağ hatası: bir sonraki turda tekrar dene
            error = data.get("error")
            if error == "authorization_pending":
                continue
            if error == "slow_down":
                interval = int(data.get("interval", interval + 5))
                continue
            with self._lock:
                if poll_id != self._poll_id:
                    return
                self.pending = None
                if error:
                    self.error = {"access_denied": "Giriş iptal edildi.",
                                  "expired_token": "Kodun süresi doldu, yeniden deneyin."}.get(
                        error, f"GitHub girişi başarısız: {data.get('error_description') or error}")
                    return
                self._token = data.get("access_token")
                expires_in = data.get("expires_in")
                self._expires_at = time.time() + int(expires_in) if expires_in else None
            try:
                self.user = self._fetch_user()
            except GitHubError as exc:
                self._forget(str(exc))
                return
            if self._remember:
                self._save()
            return

    def logout(self) -> None:
        self.cancel_login()
        self._forget()
        self.error = None

    # ---------- GitHub API ----------
    @staticmethod
    def _json(r: requests.Response) -> dict:
        try:
            return r.json()
        except ValueError:
            return {"message": r.text[:200]}

    def _api(self, method: str, path: str, expected=(200, 201), **kwargs) -> dict:
        if not self.logged_in:
            raise GitHubError("GitHub'a giriş yapılmamış.", 401)
        headers = dict(API_HEADERS, Authorization=f"Bearer {self._token}")
        try:
            r = self._http.request(method, f"{self.api_url}{path}", headers=headers, timeout=30, **kwargs)
        except requests.RequestException as exc:
            raise GitHubError(f"GitHub'a ulaşılamadı: {exc}", 502)
        if r.status_code == 401:
            self._forget("Oturum süresi doldu ya da izin geri alındı, yeniden giriş yapın.")
            raise GitHubError(self.error, 401)
        if r.status_code not in expected:
            data = self._json(r)
            raise GitHubError(f"GitHub {r.status_code}: {data.get('message', '')}", r.status_code)
        return self._json(r) if r.content else {}

    def _fetch_user(self) -> dict:
        user = self._api("GET", "/user")
        return {k: user.get(k) for k in ("login", "name", "avatar_url", "html_url")}

    # ---------- yayınlama ----------
    def _create_repo(self, base_name: str, description: str) -> dict:
        """Yeni repo açar; ad kullanılıyorsa -2, -3 ... dener. Mevcut repoya dokunmaz."""
        for n in range(1, 21):
            name = base_name if n == 1 else f"{base_name}-{n}"
            try:
                return self._api("POST", "/user/repos", expected=(201,), json={
                    "name": name, "description": description, "private": False,
                    "auto_init": True, "has_wiki": False})
            except GitHubError as exc:
                if exc.status == 422:  # "name already exists on this account"
                    continue
                raise
        raise GitHubError("Uygun bir repo adı bulunamadı (20 deneme).", 409)

    def _assert_ours(self, record: dict) -> None:
        """Yazmadan önce: repo bu platformun açtığı ve kayıtlı olan repo mu, sahibi
        şu anki kullanıcı mı? Değilse hiçbir istek gönderilmez."""
        login = (self.user or {}).get("login")
        if not record or record.get("owner") != login or \
                not record.get("full_name", "").startswith(f"{login}/"):
            raise GitHubError("Bu repo bu oturumun açtığı bir repo değil; yazılmadı.", 403)

    def publish(self, conn, requirement_id: int, requirement_text: str, files: dict,
                message: str) -> dict:
        if not files:
            raise GitHubError("Gönderilecek dosya yok: bu yapımda dosya üretilmedi.", 400)
        if not self.logged_in:
            raise GitHubError("Önce GitHub ile giriş yapın.", 401)
        login = self.user["login"]
        ensure_table(conn)
        record = repo_record(conn, requirement_id)
        created = False
        if record and record["owner"] != login:
            record = None  # başka bir hesapla gönderilmiş; bu kullanıcı için yeni repo
        if record is None:
            repo = self._create_repo(
                repo_slug(requirement_text),
                f"CM6453 Agent Platform tarafından üretildi: {requirement_text[:200]}")
            owner = repo["owner"]["login"]
            if owner != login:
                raise GitHubError("GitHub beklenmeyen bir hesapta repo açtı; yazılmadı.", 502)
            now = datetime.now(timezone.utc).isoformat(timespec="seconds")
            record = {"owner": owner, "full_name": repo["full_name"], "html_url": repo["html_url"],
                      "default_branch": repo.get("default_branch") or "main"}
            conn.execute(
                "INSERT OR REPLACE INTO github_repos (requirement_id, owner, full_name, html_url, "
                "default_branch, created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
                (requirement_id, owner, record["full_name"], record["html_url"],
                 record["default_branch"], now, now))
            conn.commit()
            created = True
            try:
                self._api("PUT", f"/repos/{record['full_name']}/topics",
                          json={"names": [config.GITHUB_TOPIC]})
            except GitHubError:
                pass  # etiket olmasa da olur
        self._assert_ours(record)
        commit = self._commit_files(record, files, message)
        now = datetime.now(timezone.utc).isoformat(timespec="seconds")
        conn.execute("UPDATE github_repos SET last_commit_sha = ?, last_commit_url = ?, updated_at = ? "
                     "WHERE requirement_id = ?", (commit["sha"], commit["html_url"], now, requirement_id))
        conn.commit()
        return {"created": created, "full_name": record["full_name"], "html_url": record["html_url"],
                "commit_sha": commit["sha"], "commit_url": commit["html_url"], "files": len(files)}

    def _commit_files(self, record: dict, files: dict, message: str) -> dict:
        """Bütün dosyaları tek commit olarak gönderir (Git Data API)."""
        repo, branch = record["full_name"], record["default_branch"]
        ref = None
        for attempt in range(5):  # yeni açılan repoda ilk commit birkaç saniye gecikebilir
            try:
                ref = self._api("GET", f"/repos/{repo}/git/ref/heads/{branch}")
                break
            except GitHubError as exc:
                if exc.status not in (404, 409) or attempt == 4:
                    raise
                self._sleep(1.5)
        parent = ref["object"]["sha"]
        base_tree = self._api("GET", f"/repos/{repo}/git/commits/{parent}")["tree"]["sha"]
        tree = []
        for path, content in sorted(files.items()):
            blob = self._api("POST", f"/repos/{repo}/git/blobs", expected=(201,),
                             json={"content": content, "encoding": "utf-8"})
            tree.append({"path": path, "mode": "100644", "type": "blob", "sha": blob["sha"]})
        new_tree = self._api("POST", f"/repos/{repo}/git/trees", expected=(201,),
                             json={"base_tree": base_tree, "tree": tree})
        commit = self._api("POST", f"/repos/{repo}/git/commits", expected=(201,),
                           json={"message": message, "tree": new_tree["sha"], "parents": [parent]})
        self._api("PATCH", f"/repos/{repo}/git/refs/heads/{branch}", json={"sha": commit["sha"]})
        return {"sha": commit["sha"],
                "html_url": commit.get("html_url") or f"{record['html_url']}/commit/{commit['sha']}"}
