"""RAIF DGX Spark ile otomatik plan analizi (Sprint 5).

Planın analiz adımını üniversitenin DGX Spark'ındaki büyük modele (qwen3:30b-a3b) yaptırır.
DGX'e SSH yalnızca okul ağından açık, ama RAIF'in web arayüzü her yerden açık; bu modül
arayüzün yaptığı işi kendisi yapar:

    giriş -> iş betiğini workspace'e yükle -> GPU işini başlat -> /outputs/<ad>.json'u bekle
    -> indir -> yüklenen ve üretilen dosyaları sil

Ayarlar git'e girmeyen shared/raif_local.json dosyasında (örnek: raif_local.example.json).
Dosya yoksa ya da bir adım başarısız olursa None döner ve Master planı kendi modeliyle yapar.
Yalnızca standart kütüphane kullanılır.
"""
from __future__ import annotations

import html
import http.cookiejar
import json
import os
import re
import ssl
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from html.parser import HTMLParser
from pathlib import Path
from typing import Callable, Optional

ROOT = Path(__file__).resolve().parent.parent
SETTINGS_FILE = ROOT / "shared" / "raif_local.json"
DEFAULTS = {"url": "https://raif.beykoz.edu.tr", "model": "qwen3:30b-a3b", "timeout_min": 10,
            "poll_sn": 5, "enabled": True, "num_ctx": 16384, "num_predict": 8000,
            # ekip modunda DGX'in üstlendiği görevler ([] = yalnızca plan); priority_tasks boştaysa hep
            # DGX'e gider, diğerlerini DGX boşta kalmasın diye bilgisayarlarla eşit şartta alır
            "tasks": ["backend", "frontend", "testing", "database"], "priority_tasks": ["backend"],
            "task_timeout_min": 20}
FINISHED = {"completed", "failed", "error", "cancelled", "canceled", "stopped", "succeeded",
            "success", "finished", "killed", "timeout"}


class RaifError(Exception):
    pass


def settings(path: Optional[str] = None) -> Optional[dict]:
    """Ayarlar ya da None (dosya yok, kapalı, eksik alan). CM_RAIF=0 ile kapatılır;
    CM_RAIF_CONFIG başka bir dosya gösterir."""
    if os.environ.get("CM_RAIF", "").strip() == "0":
        return None
    file = Path(path or os.environ.get("CM_RAIF_CONFIG") or SETTINGS_FILE)
    try:
        data = json.loads(file.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return None
    conf = {**DEFAULTS, **{k: v for k, v in data.items() if v not in (None, "")}}
    if not conf.get("enabled") or not all(conf.get(k) for k in ("username", "password", "project_id")):
        return None
    conf["url"] = str(conf["url"]).rstrip("/")
    return conf


def label(conf: Optional[dict] = None) -> str:
    """Panelde ve raporda: 'RAIF DGX qwen3:30b-a3b' ya da ''."""
    conf = settings() if conf is None else conf
    return f"RAIF DGX {conf['model']}" if conf else ""


class _Tables(HTMLParser):
    """Sayfadaki tabloların satırları (hücre metinleri) ve <pre> metni."""

    def __init__(self):
        super().__init__()
        self.rows, self.pre = [], []
        self._row, self._cell, self._in_pre = None, None, False

    def handle_starttag(self, tag, attrs):
        if tag == "tr":
            self._row = []
        elif tag in ("td", "th") and self._row is not None:
            self._cell = []
        elif tag == "pre":
            self._in_pre = True

    def handle_endtag(self, tag):
        if tag in ("td", "th") and self._row is not None and self._cell is not None:
            self._row.append(" ".join("".join(self._cell).split()))
            self._cell = None
        elif tag == "tr" and self._row is not None:
            self.rows.append(self._row)
            self._row = None
        elif tag == "pre":
            self._in_pre = False

    def handle_data(self, data):
        if self._cell is not None:
            self._cell.append(data)
        if self._in_pre:
            self.pre.append(data)


def _parse(page: str) -> _Tables:
    t = _Tables()
    t.feed(page)
    return t


def ssl_context() -> ssl.SSLContext:
    """Sertifika her zaman doğrulanır. python.org'un macOS Python'u sistemin kök sertifikalarını
    görmez (CERTIFICATE_VERIFY_FAILED, Turgay'ın Mac'i 20261204); requests ile gelen certifi
    paketi varsa kök sertifikalar oradan alınır."""
    try:
        import certifi
        return ssl.create_default_context(cafile=certifi.where())
    except ImportError:
        return ssl.create_default_context()


class RaifClient:
    """RAIF web arayüzü: bir oturum (çerez) ve bir DGX projesi."""

    def __init__(self, url: str, username: str, password: str, project_id, timeout: float = 30):
        self.url = url.rstrip("/")
        self.username, self.password = username, password
        self.project = str(project_id)
        self.timeout = timeout
        self.opener = urllib.request.build_opener(
            urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar()),
            urllib.request.HTTPSHandler(context=ssl_context()))

    # ---------- HTTP ----------
    def _request(self, path: str, data: Optional[bytes] = None, headers: Optional[dict] = None):
        req = urllib.request.Request(self.url + path, data=data, headers=headers or {})
        try:
            with self.opener.open(req, timeout=self.timeout) as resp:
                return resp.geturl(), resp.status, resp.headers.get("Content-Type", ""), resp.read()
        except urllib.error.HTTPError as exc:
            return exc.geturl(), exc.code, exc.headers.get("Content-Type", "") if exc.headers else "", exc.read()
        except (urllib.error.URLError, OSError) as exc:
            raise RaifError(f"RAIF'e ulaşılamadı: {exc}") from exc

    def _get(self, path: str) -> str:
        final, status, _ctype, body = self._request(path)
        text = body.decode("utf-8", "replace")
        if "/auth/login" in final and 'name="password"' in text:
            raise RaifError("RAIF oturumu yok ya da sona erdi")
        if status >= 400:
            raise RaifError(f"{path}: HTTP {status}")
        return text

    def _post(self, path: str, fields: dict) -> str:
        data = urllib.parse.urlencode(fields).encode()
        final, status, _ctype, body = self._request(
            path, data, {"Content-Type": "application/x-www-form-urlencoded"})
        if status >= 400:
            raise RaifError(f"{path}: HTTP {status}")
        return body.decode("utf-8", "replace")

    @property
    def _base(self) -> str:
        return f"/dgx/projects/{self.project}"

    # ---------- adımlar ----------
    def login(self) -> None:
        self._request("/auth/login")   # oturum çerezi
        final, status, _ctype, body = self._request(
            "/auth/login", urllib.parse.urlencode({"username": self.username, "password": self.password}).encode(),
            {"Content-Type": "application/x-www-form-urlencoded"})
        text = body.decode("utf-8", "replace")
        if status >= 400 or ("/auth/login" in final and 'name="password"' in text):
            raise RaifError("RAIF girişi başarısız (kullanıcı adı ya da şifre; raif_local.json)")

    def _csrf(self, folder: str) -> str:
        page = self._get(f"{self._base}/files?path={urllib.parse.quote(folder)}")
        m = re.search(r'name="csrf_token"\s+value="([^"]+)"', page) or \
            re.search(r'value="([^"]+)"\s+name="csrf_token"', page)
        if not m:
            raise RaifError(f"dosya sayfasında güvenlik anahtarı (csrf) bulunamadı: {folder}")
        return html.unescape(m.group(1))

    def upload(self, folder: str, name: str, content: bytes) -> None:
        token = self._csrf(folder)
        boundary = "----cm6453" + uuid.uuid4().hex
        parts = []
        for key, value in (("csrf_token", token), ("action", "upload_file"), ("relative_path", folder)):
            parts.append(f'--{boundary}\r\nContent-Disposition: form-data; name="{key}"\r\n\r\n{value}\r\n'.encode())
        parts.append(f'--{boundary}\r\nContent-Disposition: form-data; name="upload_file"; filename="{name}"\r\n'
                     "Content-Type: text/x-python\r\n\r\n".encode() + content + b"\r\n")
        parts.append(f"--{boundary}--\r\n".encode())
        _final, status, _ctype, _body = self._request(
            f"{self._base}/files", b"".join(parts), {"Content-Type": f"multipart/form-data; boundary={boundary}"})
        if status >= 400:
            raise RaifError(f"yükleme başarısız: HTTP {status}")
        if name not in self._get(f"{self._base}/files?path={urllib.parse.quote(folder)}"):
            raise RaifError(f"yüklenen dosya {folder} klasöründe görünmüyor: {name}")

    def start(self, script: str) -> int:
        page = self._post(f"{self._base}/jobs/start", {"script_name": script})
        m = re.search(r"job\s+(\d+)\s+started", page, re.I)
        if m:
            return int(m.group(1))
        for row in self.jobs():   # mesaj yoksa: tablodaki bu betiğin en yeni işi
            if row.get("script") == script and row.get("job", "").isdigit():
                return int(row["job"])
        raise RaifError("iş başlatılamadı: " + " ".join(re.sub(r"<[^>]+>", " ", page).split())[:200])

    def jobs(self) -> list:
        rows = _parse(self._get(f"{self._base}/jobs")).rows
        head = next((r for r in rows if r and r[0].lower() == "job"), None)
        if not head:
            return []
        keys = [h.lower() for h in head]
        return [dict(zip(keys, r)) for r in rows if r is not head and r and r[0].isdigit()]

    def status(self, job: int) -> str:
        return next((r.get("status", "") for r in self.jobs() if r.get("job") == str(job)), "")

    def log(self, job: int) -> str:
        t = _parse(self._get(f"{self._base}/jobs/{job}/log"))
        return "".join(t.pre).strip()

    def download(self, path: str) -> Optional[bytes]:
        """Dosyanın içeriği; dosya yoksa None."""
        _final, status, ctype, body = self._request(
            f"{self._base}/files/download?file={urllib.parse.quote(path)}")
        if status != 200 or "text/html" in ctype.lower():
            return None
        return body

    def delete(self, folder: str, path: str) -> None:
        self._post(f"{self._base}/files", {"csrf_token": self._csrf(folder), "action": "delete_path",
                                           "relative_path": folder, "target_path": path})


def run_job(conf: dict, code: str, stem: str, say: Callable[[str], None], *, what: str = "sonuç",
            fallback: str = "", timeout_min: Optional[float] = None, client: Optional[RaifClient] = None,
            sleep=time.sleep, clock=time.monotonic, info: Optional[dict] = None,
            extra_outputs: tuple = ("_bilgi.json",)) -> Optional[str]:
    """Bir iş betiğini RAIF'te çalıştırır: giriş -> workspace/<stem>.py yükle -> GPU işi ->
    /outputs/<stem>.json'u bekle -> indir -> oluşturulan dosyaları sil. Betik başarısızlıkta
    /outputs/<stem>_ham.txt yazabilir. Döner: <stem>.json'un metni ya da None (sebebi say ile
    söylenir; fallback notun sonuna eklenir: '; Master kendi modeliyle planlıyor' gibi).
    info: job, seconds, error doldurulur."""
    info = {} if info is None else info
    began = clock()
    tail_note = f"; {fallback}" if fallback else ""

    def fail(msg):
        info["error"] = msg
        say(msg + tail_note)
        return None

    script = stem + ".py"
    client = client or RaifClient(conf["url"], conf["username"], conf["password"], conf["project_id"])
    created = []
    try:
        client.login()
        client.upload("workspace", script, code.encode("utf-8"))
        created.append(("workspace", f"workspace/{script}"))
        job = client.start(script)
        info["job"] = job
        say(f"RAIF DGX: iş {job} başladı ({conf['model']})")
        limit = float(timeout_min if timeout_min is not None else conf["timeout_min"])
        deadline = clock() + limit * 60
        extras = [("outputs", f"outputs/{stem}{suffix}") for suffix in extra_outputs]

        def result():
            """İşin sonucu: ('json', metin), ('ham', None) ya da None (henüz yok)."""
            raw = client.download(f"outputs/{stem}.json")
            if raw is not None:
                created.extend([("outputs", f"outputs/{stem}.json"), *extras])
                info["seconds"] = round(clock() - began, 1)
                say(f"RAIF DGX: iş {job} bitti, {what} alındı ({info['seconds']:.0f} sn)")
                return "json", raw.decode("utf-8-sig")
            if client.download(f"outputs/{stem}_ham.txt") is not None:
                created.extend([("outputs", f"outputs/{stem}_ham.txt"), *extras])
                fail(f"RAIF DGX: iş {job} geçerli JSON üretmedi")
                return "ham", None
            return None

        status = ""
        while clock() < deadline:
            got = result()
            if got:
                return got[1]
            status = client.status(job)
            if status.lower() in FINISHED:
                sleep(min(float(conf["poll_sn"]), 3))   # sonuç dosyası durumdan hemen sonra yazılmış olabilir
                got = result()
                if got:
                    return got[1]
                tail = client.log(job)[-300:].replace("\n", " ")
                return fail(f"RAIF DGX: iş {job} '{status}' ile bitti, {what} yok ({tail})")
            sleep(float(conf["poll_sn"]))
        return fail(f"RAIF DGX: iş {job} {limit:g} dk içinde bitmedi (durum: {status or '?'})")
    except RaifError as exc:
        return fail(f"RAIF DGX kullanılamadı: {exc}")
    finally:
        for folder, path in created:   # yalnızca bu işin yüklediği/ürettiği dosyalar
            try:
                client.delete(folder, path)
            except RaifError:
                pass


def analysis_via_raif(requirement: str, say: Callable[[str], None] = print, conf: Optional[dict] = None,
                      client: Optional[RaifClient] = None, sleep=time.sleep, clock=time.monotonic,
                      info: Optional[dict] = None) -> Optional[str]:
    """Analiz cevabı (modelin ham metni) ya da None. say: panele/rapora not.
    info: panel için doldurulur (model, job, seconds; başarısızsa error)."""
    conf = conf or settings()
    if not conf:
        return None
    info = {} if info is None else info
    info.update(model=conf["model"])
    sys.path.insert(0, str(ROOT))
    import raif_hazirla   # noqa: E402  (build_plan'ı içe aktarır; burada zaten yüklü)

    stem = "cm_plan_" + time.strftime("%Y%m%d_%H%M%S") + "_" + uuid.uuid4().hex[:4]
    code = raif_hazirla.build(requirement, conf["model"], int(conf["num_ctx"]), int(conf["num_predict"]),
                              out_stem=stem)
    return run_job(conf, code, stem, say, what="analiz", fallback="Master kendi modeliyle planlıyor",
                   client=client, sleep=sleep, clock=clock, info=info)


def main(argv=None) -> int:
    """Elle deneme: python3 master-agent/raif_client.py "<gereksinim>" -> analiz_raif.json"""
    import argparse
    ap = argparse.ArgumentParser(description="RAIF DGX'te plan analizi (shared/raif_local.json ile)")
    ap.add_argument("gereksinim")
    ap.add_argument("--cikti", default="analiz_raif.json")
    args = ap.parse_args(argv)
    conf = settings()
    if not conf:
        print("shared/raif_local.json yok ya da eksik (örnek: shared/raif_local.example.json)")
        return 1
    started = time.time()
    raw = analysis_via_raif(args.gereksinim, print, conf)
    if raw is None:
        return 1
    Path(args.cikti).write_text(raw, encoding="utf-8")
    print(f"Yazıldı: {args.cikti} ({time.time() - started:.0f} sn)")
    return 0


if __name__ == "__main__":
    sys.path.insert(0, str(ROOT / "master-agent"))
    sys.exit(main())
