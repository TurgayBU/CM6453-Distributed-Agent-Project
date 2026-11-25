"""
Worker Agent HTTP sunucusu (S2-08).

Her worker ajan (frontend, backend, database, testing) bu sunucuyu kendi
bilgisayarında çalıştırır. Master Agent ajanla shared/protocol.py'deki
mesajlarla konuşur:

    GET  /heartbeat     -> HEARTBEAT mesajı (ajan ayakta mı, online/busy)
    POST /task          <- TASK_ASSIGN, yanıt TASK_ACK (kabul / ret)
    GET  /tasks         -> ajan kuyruğundaki görevler (izleme / debug)
    GET  /results       -> ajanın son ürettiği TASK_RESULT mesajları (debug)
    POST /tasks/clear   -> kuyruğu boşaltır

S3-05: Ajan görevi kuyruğa aldıktan sonra arka plandaki görev çalıştırıcı
(task_runner.TaskRunner) görevi sırayla işler: rolün prompt'unu kurar, ajanın
modelini çağırır, çıktıyı kontrol eder ve sonucu TASK_RESULT mesajıyla
Master'a (POST {master_url}/api/results) gönderir. Görev kuyruktan ancak
sonuç gönderildikten sonra çıkar; kuyruk boşalınca ajan tekrar "online" olur.

Çalıştırma:
    python worker-agents/common/agent_server.py --name agent_melisa \
        --category frontend --port 8101 --model qwen2.5-coder:7b \
        --master-url http://<master-ip>:8000
"""
import argparse
import json
import logging
import sys
import threading
from collections import deque
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Callable, Optional

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))  # repo kökü
from shared import protocol  # noqa: E402

logger = logging.getLogger(__name__)

DEFAULT_MAX_QUEUE = 5
MAX_BODY_BYTES = 1_000_000


class WorkerAgent:
    """Bir worker ajanın durumu ve görev kuyruğu (thread-safe)."""

    def __init__(self, name: str, category: str, model_name: Optional[str] = None,
                 max_queue: int = DEFAULT_MAX_QUEUE) -> None:
        if category not in protocol.WORKER_CATEGORIES:
            raise ValueError(f"Geçersiz kategori: {category!r}")
        self.name = name
        self.category = category
        self.model_name = model_name
        self.max_queue = max_queue
        self.queue: list[dict] = []
        self.results: deque = deque(maxlen=20)  # son TASK_RESULT mesajları (S3-05)
        self._lock = threading.Lock()
        self._has_work = threading.Condition(self._lock)

    @property
    def status(self) -> str:
        with self._lock:
            return "busy" if self.queue else "online"

    def heartbeat(self) -> dict:
        with self._lock:
            current = self.queue[0]["task_id"] if self.queue else None
            status = "busy" if self.queue else "online"
        return protocol.make_heartbeat(
            agent_name=self.name, status=status, category=self.category,
            current_task=current, model_name=self.model_name,
        )

    def receive_task(self, message: dict) -> dict:
        """TASK_ASSIGN mesajını işler, TASK_ACK döndürür.

        Geçersiz mesajda `protocol.ProtocolError` fırlatır (sunucu 400 döner).
        """
        msg = protocol.validate_message(message, expected_type=protocol.TASK_ASSIGN)
        task_id = msg["task_id"]
        reassigned = bool((msg.get("context") or {}).get("reassigned_from"))
        if msg["category"] != self.category and not reassigned:
            return protocol.make_task_ack(
                task_id, self.name, accepted=False,
                reason=f"Kategori uyuşmuyor: ajan {self.category}, görev {msg['category']}",
            )
        with self._lock:
            if any(t["task_id"] == task_id for t in self.queue):
                return protocol.make_task_ack(task_id, self.name, accepted=True,
                                              reason="Görev zaten kuyrukta")
            if len(self.queue) >= self.max_queue:
                return protocol.make_task_ack(
                    task_id, self.name, accepted=False,
                    reason=f"Kuyruk dolu ({self.max_queue} görev)",
                )
            self.queue.append(msg)
            self._has_work.notify_all()
        logger.info("%s görevi kabul etti: %s", self.name, task_id)
        return protocol.make_task_ack(task_id, self.name, accepted=True)

    def list_tasks(self) -> list[dict]:
        with self._lock:
            return list(self.queue)

    def next_task(self, timeout: Optional[float] = None) -> Optional[dict]:
        """S3-05: Sıradaki görevi döndürür ama kuyruktan çıkarmaz (görev çalışırken
        ajan "busy" görünsün). Kuyruk boşsa en fazla `timeout` saniye bekler."""
        with self._has_work:
            if not self.queue:
                self._has_work.wait(timeout)
            return dict(self.queue[0]) if self.queue else None

    def finish_task(self, task_id: str, result: Optional[dict] = None) -> bool:
        """S3-05: Bitmiş görevi kuyruktan çıkarır, sonucu son sonuçlar listesine ekler."""
        with self._lock:
            if result is not None:
                self.results.append(result)
            for i, t in enumerate(self.queue):
                if t["task_id"] == task_id:
                    del self.queue[i]
                    return True
            return False

    def list_results(self) -> list[dict]:
        with self._lock:
            return list(self.results)

    def clear(self) -> int:
        with self._lock:
            n = len(self.queue)
            self.queue.clear()
            return n


def make_handler(agent: WorkerAgent):
    class AgentHandler(BaseHTTPRequestHandler):
        def log_message(self, fmt, *args):  # sunucu loglarını logging'e yönlendir
            logger.debug("%s - " + fmt, self.address_string(), *args)

        def _send(self, status: int, payload) -> None:
            body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Access-Control-Allow-Origin", "*")
            self.end_headers()
            self.wfile.write(body)

        def _path(self) -> str:
            return self.path.split("?", 1)[0].rstrip("/") or "/"

        def do_GET(self):  # noqa: N802
            path = self._path()
            if path == "/heartbeat":
                return self._send(HTTPStatus.OK, agent.heartbeat())
            if path == "/tasks":
                return self._send(HTTPStatus.OK, {"agent_name": agent.name, "tasks": agent.list_tasks()})
            if path == "/results":
                return self._send(HTTPStatus.OK, {"agent_name": agent.name,
                                                  "results": agent.list_results()})
            return self._send(HTTPStatus.NOT_FOUND, {"error": "Bilinmeyen endpoint"})

        def do_POST(self):  # noqa: N802
            path = self._path()
            if path == "/tasks/clear":
                return self._send(HTTPStatus.OK, {"cleared": agent.clear()})
            if path != "/task":
                return self._send(HTTPStatus.NOT_FOUND, {"error": "Bilinmeyen endpoint"})
            length = int(self.headers.get("Content-Length") or 0)
            if length <= 0 or length > MAX_BODY_BYTES:
                return self._send(HTTPStatus.BAD_REQUEST, {"error": "Geçersiz istek boyutu"})
            try:
                message = json.loads(self.rfile.read(length).decode("utf-8"))
                ack = agent.receive_task(message)
            except (UnicodeDecodeError, json.JSONDecodeError):
                return self._send(HTTPStatus.BAD_REQUEST, {"error": "Geçerli JSON değil"})
            except protocol.ProtocolError as exc:
                return self._send(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
            status = HTTPStatus.ACCEPTED if ack["accepted"] else HTTPStatus.CONFLICT
            return self._send(status, ack)

    return AgentHandler


def make_server(agent: WorkerAgent, host: str = "0.0.0.0", port: int = 8101) -> ThreadingHTTPServer:
    """Ajan sunucusunu oluşturur (port=0 verilirse boş bir port seçilir)."""
    return ThreadingHTTPServer((host, port), make_handler(agent))


class HeartbeatSender:
    """Ajanın durumunu düzenli aralıklarla Master'ın izleme API'sine bildirir
    (requirements-service: POST /api/agents/status). Bu, Master'ın /heartbeat
    yoklamasına (agent_status.py) ek, ajan tarafından başlatılan yoldur."""

    def __init__(self, agent: WorkerAgent, master_url: str, interval: float = 30,
                 post: Optional[Callable] = None) -> None:
        self.agent = agent
        self.url = master_url.rstrip("/") + "/api/agents/status"
        self.interval = interval
        self._post = post
        self._stop = threading.Event()
        self._connected: Optional[bool] = None  # uyarıyı yalnızca durum değişince yaz

    def send_once(self) -> bool:
        post = self._post
        if post is None:
            import requests
            post = requests.post
        try:
            r = post(self.url, json={"agent_name": self.agent.name, "status": self.agent.status},
                     timeout=5)
            sent = 200 <= r.status_code < 300
            reason = f"HTTP {r.status_code}"
        except Exception as exc:  # Master kapalıysa ajan çalışmaya devam etsin
            sent = False
            text = str(exc)
            reason = ("bağlantı reddedildi: panel açık değil ya da Tailscale modunda değil"
                      if "refused" in text.lower() else text[:160])
        if sent and self._connected is not True:
            logger.warning("Panele bağlandı: %s", self.url.rsplit("/api/", 1)[0])
        elif not sent and self._connected is not False:
            logger.warning("Panele ulaşılamıyor (%s). Ajan çalışmaya devam ediyor, "
                           "panel açılınca kendiliğinden bağlanır.", reason)
        self._connected = sent
        return sent

    def start(self) -> threading.Thread:
        def loop():
            while not self._stop.is_set():
                self.send_once()
                self._stop.wait(self.interval)
        t = threading.Thread(target=loop, daemon=True)
        t.start()
        return t

    def stop(self) -> None:
        self._stop.set()


def main(argv=None) -> None:
    from shared import config

    p = argparse.ArgumentParser(description="Worker Agent sunucusu (S2-08)")
    p.add_argument("--name", required=True, help="DB'deki ajan adı, ör. agent_melisa")
    p.add_argument("--category", required=True, choices=protocol.WORKER_CATEGORIES)
    p.add_argument("--port", type=int, default=8101)
    p.add_argument("--host", default="0.0.0.0")
    p.add_argument("--model", default=None, help="Ajanın kullandığı Ollama modeli")
    p.add_argument("--master-url", default=None,
                   help="Verilirse durum düzenli olarak Master'a bildirilir ve görev "
                        "sonuçları (TASK_RESULT) POST {master-url}/api/results adresine gönderilir")
    p.add_argument("--ollama", default=config.OLLAMA_HOST,
                   help="Ajanın modelini çalıştıran Ollama adresi")
    args = p.parse_args(argv)

    from task_runner import TaskRunner, ollama_llm_factory

    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
    agent = WorkerAgent(args.name, args.category, model_name=args.model)
    server = make_server(agent, args.host, args.port)
    sender = None
    if args.master_url:
        sender = HeartbeatSender(agent, args.master_url, interval=config.HEARTBEAT_INTERVAL)
        sender.start()
    else:
        print("Uyarı: --master-url verilmedi; görev sonuçları Master'a gönderilmeyecek "
              "(GET /results ile görülebilir).")
    if args.ollama == config.OLLAMA_HOST and args.model:
        # Elle başlatmada da Ollama'yı bul: WSL'de Ollama Windows'ta olabilir
        from pool_worker import find_ollama
        found, models = find_ollama()
        if models is None:
            print(f"Uyarı: Ollama'ya ulaşılamadı ({args.ollama}). Görevler LLM çağrısında hata "
                  "verir. Ollama'yı açın; WSL'de Ollama Windows'taysa: "
                  "export OLLAMA_HOST=http://<windows-ip>:11434")
        else:
            if found != args.ollama:
                print(f"Ollama bu adreste bulundu: {found}")
            args.ollama = found
            if args.model not in models and f"{args.model}:latest" not in models:
                print(f"Uyarı: {args.model} modeli Ollama'da yok. İndirin: ollama pull {args.model}")
    runner = TaskRunner(agent, master_url=args.master_url,
                        llm_factory=ollama_llm_factory(args.ollama))
    runner.start()
    print(f"{agent.name} ({agent.category}) dinliyor: http://{args.host}:{server.server_port}")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nKapatılıyor...")
    finally:
        runner.stop()
        if sender:
            sender.stop()
        server.server_close()


if __name__ == "__main__":
    main()
