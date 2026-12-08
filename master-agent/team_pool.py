"""
Ekip havuzu: ekip arkadaşlarının kendi panellerinden "Ekibe katıl" ile eklediği bilgisayarlar.

Master Agent görevleri böler ve atar (değişmedi). Ekip modunda görevler "ekip" adlı
sanal ajana atanır; asıl bilgisayar görev GÖNDERİLİRKEN seçilir:

- O an boşta olan ve modeli görevin yetenek ağırlıklarına en uygun bilgisayar seçilir
  (Sprint 2 model ölçümleri; ölçülmemiş model için ortalama puan).
- Boşta bilgisayar yoksa görev ortak sırada bekler; ilk boşalan bilgisayar alır.

Bağlantıyı katılan bilgisayar açar: birkaç saniyede bir Master'a "bana iş var mı?"
(POST /api/pool/next) diye sorar, sonucu POST /api/results ile gönderir. Master'ın
katılan bilgisayara bağlanması gerekmez (WSL, güvenlik duvarı sorunları olmaz).
"""
import json
import re
import threading
import time
from pathlib import Path
from typing import Callable, Optional

POOL_AGENT = "ekip"                 # görevlerin atandığı sanal ajan
MEMBER_PREFIX = "ekip/"             # katılan bilgisayarların agents tablosundaki adı: ekip/esra
OFFLINE_AFTER = 15.0                # bu kadar saniye soru gelmeyen bilgisayar "bağlı değil"
DEFAULT_SKILLS = {"coding": 60.0, "reasoning": 60.0, "context": 60.0}
SKILLS = ("coding", "reasoning", "context")
NAME_RE = re.compile(r"[^a-z0-9_-]+")

EVAL_JSON = (Path(__file__).resolve().parent.parent / "worker-agents" / "database-agent" / "db"
             / "model_eval_zor_sonuclari.json")


def is_pool_agent(name) -> bool:
    """'ekip' sanal ajanı ya da katılan bir bilgisayar mı (ajan kartlarında gösterilmez)."""
    name = str(name or "")
    return name == POOL_AGENT or name.startswith(MEMBER_PREFIX)


def clean_name(name: str) -> str:
    """Cihaz adını güvenli bir ajan adına çevirir: "Esra's PC" -> "esra-s-pc"."""
    name = NAME_RE.sub("-", str(name or "").strip().lower()).strip("-")
    return name[:40]


def load_model_scores(path: Path = EVAL_JSON) -> dict:
    """Sprint 2 ölçümleri: {model: {coding, reasoning, context}}."""
    try:
        data = json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return {}
    out = {}
    for item in data if isinstance(data, list) else []:
        try:
            out[item["model"]] = {k: float(item[k]) for k in SKILLS}
        except (KeyError, TypeError, ValueError):
            continue
    return out


class TeamPool:
    def __init__(self, on_event: Optional[Callable] = None, model_scores: Optional[dict] = None,
                 offline_after: float = OFFLINE_AFTER, clock: Callable[[], float] = time.time,
                 max_reclaims: int = 2) -> None:
        self._lock = threading.Lock()
        self._event = on_event or (lambda *a, **k: None)
        self.scores = model_scores if model_scores is not None else load_model_scores()
        self.offline_after = offline_after
        self._clock = clock
        self.max_reclaims = max_reclaims
        self.members: dict = {}          # ad -> bilgi
        self.waiting: list = []          # hiçbir bilgisayara verilemeyen görevler (payload)
        self.exhausted_reclaims: list = []  # max_reclaims aşılınca durdurulan görevler
        self._reclaim_counts: dict[str, int] = {}
        self._reclaim_excluded: dict[str, set[str]] = {}

    # ---------- üyeler ----------
    def skills_for(self, model: Optional[str]) -> dict:
        base = (model or "").replace(" (no-think)", "")
        return dict(self.scores.get(model) or self.scores.get(base) or DEFAULT_SKILLS)

    def _active(self, m: dict) -> bool:
        return self._clock() - m["last_seen"] <= self.offline_after

    def touch(self, name: str, model: str, ip: Optional[str] = None,
              platform: Optional[str] = None) -> dict:
        """Bilgisayar sordukça çağrılır: kaydeder ya da bilgilerini tazeler."""
        name = clean_name(name)
        if not name:
            raise ValueError("Cihaz adı boş olamaz")
        if not model or len(str(model)) > 100:
            raise ValueError("Geçerli bir model seçilmeli")
        with self._lock:
            m = self.members.get(name)
            if m is not None and self._active(m) and ip and m.get("ip") and m["ip"] != ip:
                raise ValueError(f"'{name}' adı ekipte başka bir bilgisayarda ({m['ip']}) kullanılıyor; "
                                 "'Görünecek ad' alanına farklı bir ad yazın.")
            new = m is None or not self._active(m)
            if m is None:
                m = self.members[name] = {"name": name, "outbox": [], "running": None,
                                          "done": 0, "failed": 0, "joined_at": self._clock()}
            m.update(model=str(model), ip=ip, platform=platform, last_seen=self._clock(),
                     skills=self.skills_for(model))
        if new:
            self._event("system", f"Ekibe katıldı: {name} ({model}{', ' + ip if ip else ''})",
                        agent=MEMBER_PREFIX + name)
        return m

    def leave(self, name: str) -> None:
        name = clean_name(name)
        with self._lock:
            m = self.members.get(name)
            if m is None:
                return
            m["last_seen"] = 0
            # verilip henüz alınmamış görevler ortak sıraya döner
            self.waiting[:0] = m["outbox"]
            m["outbox"] = []
        self._event("system", f"Ekipten ayrıldı: {name}", agent=MEMBER_PREFIX + name)

    def active_members(self) -> list:
        with self._lock:
            return [m for m in self.members.values() if self._active(m)]

    def is_idle(self, m: dict) -> bool:
        return m["running"] is None and not m["outbox"]

    # ---------- seçim ----------
    @staticmethod
    def _score(skills: dict, weights: Optional[dict]) -> float:
        w = weights if isinstance(weights, dict) and any(weights.get(k) for k in SKILLS) else \
            {"coding": 0.5, "reasoning": 0.3, "context": 0.2}
        total = sum(float(w.get(k, 0) or 0) for k in SKILLS) or 1.0
        return sum(skills[k] * float(w.get(k, 0) or 0) for k in SKILLS) / total

    def _excluded_names(self, payload: dict) -> set[str]:
        ctx = payload.get("context") or {}
        raw = ctx.get("excluded_agents") or []
        names = {
            clean_name(str(x).replace(MEMBER_PREFIX, "", 1))
            for x in raw if x
        }
        tid = payload.get("task_id")
        if tid and tid in self._reclaim_excluded:
            names |= self._reclaim_excluded[tid]
        return names

    def has_alternative(self, excluded) -> bool:
        """Hariç tutulanlar dışında aktif bir ekip bilgisayarı var mı?"""
        blocked = {
            clean_name(str(x).replace(MEMBER_PREFIX, "", 1))
            for x in (excluded or ()) if x
        }
        return any(m["name"] not in blocked for m in self.active_members())

    def pick(self, payload: dict) -> Optional[str]:
        """Boşta olan bilgisayarlardan göreve en uygun olanı seçer (kilit tutulurken çağrılır)."""
        excluded = self._excluded_names(payload)
        idle = [
            m for m in self.members.values()
            if self._active(m) and self.is_idle(m) and m["name"] not in excluded
        ]
        if not idle:
            return None
        weights = payload.get("weights")
        idle.sort(key=lambda m: (-self._score(m["skills"], weights), m["done"], m["name"]))
        return idle[0]["name"]

    def _reclaim(self) -> list:
        """Bağlantısı kopan bilgisayarların görevleri ortak sıranın başına döner (kilit
        tutulurken çağrılır). Çalışan bilgisayar görev sürerken de sormaya devam ettiği
        için uzun LLM görevleri yanlışlıkla geri alınmaz.

        S4-06 Loop Guard: kopan makine task_id bazlı hariç tutulur ve geri alma
        sayacı artırılır; `max_reclaims` aşılırsa görev kuyruğa geri konmaz."""
        lost = []
        for m in self.members.values():
            if self._active(m) or (m["running"] is None and not m["outbox"]):
                continue
            tasks = ([m["running"]] if m["running"] else []) + m["outbox"]
            m["running"], m["outbox"] = None, []
            agent_id = MEMBER_PREFIX + m["name"]
            requeued = []
            for payload in tasks:
                tid = payload.get("task_id")
                if tid:
                    count = self._reclaim_counts.get(tid, 0) + 1
                    self._reclaim_counts[tid] = count
                    self._reclaim_excluded.setdefault(tid, set()).add(m["name"])
                else:
                    count = 1
                if self.max_reclaims >= 0 and count > self.max_reclaims:
                    self.exhausted_reclaims.append({
                        "task_id": tid,
                        "category": payload.get("category") or payload.get("task_type"),
                        "agent_name": agent_id,
                        "reclaim_count": count,
                        "max_reclaims": self.max_reclaims,
                        "payload": payload,
                    })
                else:
                    requeued.append(payload)
            if requeued:
                self.waiting[:0] = requeued
                lost.append((m["name"], requeued))
        return lost

    def drain_exhausted_reclaims(self) -> list:
        """Geri alma sınırı aşılmış görevleri döndürür ve listeyi temizler."""
        with self._lock:
            items, self.exhausted_reclaims = self.exhausted_reclaims, []
        return items

    def cancel(self, task_id: str) -> int:
        """Sonlandırılan görevin bekleyen/atamalı kopyalarını havuzdan temizler."""
        if not task_id:
            return 0
        removed = 0
        with self._lock:
            before = len(self.waiting)
            self.waiting = [t for t in self.waiting if t.get("task_id") != task_id]
            removed += before - len(self.waiting)
            for m in self.members.values():
                ob_before = len(m["outbox"])
                m["outbox"] = [t for t in m["outbox"] if t.get("task_id") != task_id]
                removed += ob_before - len(m["outbox"])
                if m["running"] and m["running"].get("task_id") == task_id:
                    m["running"] = None
                    removed += 1
            self._reclaim_counts.pop(task_id, None)
            self._reclaim_excluded.pop(task_id, None)
        return removed

    def _report_reclaimed(self, lost: list) -> None:
        for name, tasks in lost:
            titles = ", ".join(str(t.get("title")) for t in tasks)
            self._event("error", f"{name} bağlantısı koptu; görevi başka bilgisayara verilecek: {titles}",
                        agent=MEMBER_PREFIX + name)

    def assign(self, payload: dict) -> Optional[str]:
        """Görevi bir bilgisayara verir; boşta yoksa ortak sıraya koyar ve None döner."""
        with self._lock:
            lost = self._reclaim()
            name = self.pick(payload)
            if name is None:
                self.waiting.append(payload)
            else:
                self.members[name]["outbox"].append(payload)
        self._report_reclaimed(lost)
        return name

    def next_for(self, name: str, busy: Optional[bool] = None) -> tuple:
        """Bilgisayar iş isterken: (payload, sıradan_mı). Önce ona verilmiş görev,
        boştaysa ortak sıradaki en eski görev.

        busy: bilgisayarın kendi söylediği durum. Meşgulse yeni görev verilmez; görevi varken
        "boştayım" derse görev kaybolmuştur: bilgisayar yeniden boşa alınır (görev, süresi
        dolunca zaman aşımı olarak işaretlenir)."""
        name = clean_name(name)
        lost = None
        payload, from_queue = None, False
        with self._lock:
            reclaimed = self._reclaim()
            m = self.members.get(name)
            if m is not None:
                if m["running"] is not None and busy is False:
                    # Bilgisayar görevi sonucu gönderdikten SONRA kapatır; sonuç kaydedilince
                    # running zaten boşalır. Boşta deyip running hâlâ doluysa görev ya ona hiç
                    # ulaşmadı ya da sonucu Master'a ulaşmadı.
                    lost, m["running"] = m["running"], None
                    m["failed"] += 1
                if m["running"] is None and not busy:
                    if m["outbox"]:
                        payload = m["outbox"].pop(0)
                    elif self.waiting:
                        for idx, cand in enumerate(self.waiting):
                            if name not in self._excluded_names(cand):
                                payload = self.waiting.pop(idx)
                                from_queue = True
                                break
                    if payload is not None:
                        m["running"] = payload
        self._report_reclaimed(reclaimed)
        if lost is not None:
            self._event("error", f"{name}: '{lost.get('title')}' görevinin sonucu Master'a ulaşmadı",
                        agent=MEMBER_PREFIX + name, task_id=lost.get("task_id"))
        return payload, from_queue

    def complete(self, name: str, task_id: str, ok: bool) -> None:
        name = clean_name(name.replace(MEMBER_PREFIX, "", 1))
        with self._lock:
            m = self.members.get(name)
            if m is None:
                return
            if m["running"] and m["running"].get("task_id") == task_id:
                m["running"] = None
            if ok and task_id:
                self._reclaim_counts.pop(task_id, None)
                self._reclaim_excluded.pop(task_id, None)
            m["done" if ok else "failed"] += 1

    def has_active(self) -> bool:
        return bool(self.active_members())

    def best_skills(self) -> dict:
        """Seçicinin 'ekip' sanal ajanı için: aktif bilgisayarların en iyi puanları."""
        active = self.active_members()
        if not active:
            return dict(DEFAULT_SKILLS)
        return {k: max(m["skills"][k] for m in active) for k in SKILLS}

    def snapshot(self) -> dict:
        now = self._clock()
        with self._lock:
            members = []
            for m in sorted(self.members.values(), key=lambda x: x["name"]):
                active = self._active(m)
                running = m["running"]
                members.append({
                    "name": m["name"], "agent_name": MEMBER_PREFIX + m["name"],
                    "model": m["model"], "ip": m["ip"], "platform": m["platform"],
                    "status": ("busy" if (running or m["outbox"]) else "online") if active else "offline",
                    "current_task": ({"task_id": running.get("task_id"), "title": running.get("title"),
                                      "category": running.get("task_type") or running.get("category")}
                                     if running else None),
                    "queued": len(m["outbox"]),
                    "skills": dict(m["skills"]),
                    "done": m["done"], "failed": m["failed"],
                    "last_seen_seconds": round(now - m["last_seen"], 1) if m["last_seen"] else None,
                })
            return {"members": members, "waiting": len(self.waiting),
                    "active": sum(1 for x in members if x["status"] != "offline")}
