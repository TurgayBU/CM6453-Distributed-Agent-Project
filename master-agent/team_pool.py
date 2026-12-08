"""
Ekip havuzu: ekip arkadaşlarının kendi panellerinden "Ekibe katıl" ile eklediği bilgisayarlar.

Master Agent görevleri böler ve atar (değişmedi). Ekip modunda görevler "ekip" adlı
sanal ajana atanır; asıl bilgisayar görev GÖNDERİLİRKEN seçilir:

- O an boşta olan ve modeli görevin yetenek ağırlıklarına en uygun bilgisayar seçilir
  (Sprint 2 model ölçümleri; ölçülmemiş model için ortalama puan).
- Boşta bilgisayar yoksa görev ortak sırada bekler; ilk boşalan bilgisayar alır.
- Sıradaki görev (ör. bağlantısı kopan bilgisayardan geri alınan) de ilk soran
  bilgisayara değil, o an boşta olanlar arasından en uygun olana ve yalnızca ona verilir;
  görevi kaybeden bilgisayar, başka uygun bilgisayar varken yeniden seçilmez.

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
OFFLINE_AFTER = 45.0                # bu kadar saniye soru gelmeyen bilgisayar "bağlı değil"
# (15 sn'ydi: tam denemede yük altındaki bilgisayar 15 sn soramadı, görevi başkasına verildi,
#  sonucu gelince 409 ile reddedildi)
DEFAULT_SKILLS = {"coding": 60.0, "reasoning": 60.0, "context": 60.0}
SCORE_TOLERANCE = 5.0               # bu kadar puan farkı "aynı kalite" sayılır: hızlı olan seçilir
SPEED_SAMPLES = 5                   # hız için son kaç görevin süresi tutulur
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
        self.lost_by: dict = {}          # task_id -> görevi kaybeden bilgisayarlar (bağlantı koptu,
                                         #            sonucu ulaşmadı); yeniden seçilmezler
        self.exhausted_reclaims: list = []  # max_reclaims aşılınca durdurulan görevler
        self._reclaim_counts: dict[str, int] = {}
        self._reclaim_excluded: dict[str, set[str]] = {}

    # ---------- üyeler ----------
    @staticmethod
    def _norm(model) -> str:
        """Ölçüm adı ile Ollama'daki adı eşleştirir: "qwen3.5:4b (no-think)" (ölçüm,
        düşünme kapalı; ajanlar da öyle çalıştırır) = "qwen3.5:4b"; "llama3.2:latest" = "llama3.2"."""
        name = str(model or "").strip().lower().replace(" (no-think)", "")
        return name[:-len(":latest")] if name.endswith(":latest") else name

    def skills_for(self, model: Optional[str]) -> dict:
        """Modelin ölçülen puanları; ölçülmemiş model için ortalama (DEFAULT_SKILLS)."""
        if model in self.scores:
            return dict(self.scores[model])
        wanted = self._norm(model)
        for name, skills in self.scores.items():
            if self._norm(name) == wanted:
                return dict(skills)
        return dict(DEFAULT_SKILLS)

    def is_measured(self, model: Optional[str]) -> bool:
        wanted = self._norm(model)
        return any(self._norm(name) == wanted for name in self.scores)

    def _active(self, m: dict) -> bool:
        return self._clock() - m["last_seen"] <= self.offline_after

    def touch(self, name: str, model: str, ip: Optional[str] = None,
              platform: Optional[str] = None, kinds: Optional[list] = None,
              prefer: Optional[list] = None) -> dict:
        """Bilgisayar sordukça çağrılır: kaydeder ya da bilgilerini tazeler.
        kinds: yalnızca bu görev türlerini alan üye (ör. RAIF DGX). prefer: bu türlerde boştaysa
        öncelik onundur (verilmezse kinds'in hepsi); diğer türleri diğerleriyle eşit şartta alır."""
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
                     skills=self.skills_for(model), kinds=sorted(set(kinds)) if kinds else None,
                     prefer=sorted(set(prefer or kinds)) if (prefer or kinds) else None)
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
        return {
            clean_name(str(x).replace(MEMBER_PREFIX, "", 1))
            for x in raw if x
        }

    def has_alternative(self, excluded) -> bool:
        """Hariç tutulanlar dışında aktif bir ekip bilgisayarı var mı?"""
        blocked = {
            clean_name(str(x).replace(MEMBER_PREFIX, "", 1))
            for x in (excluded or ()) if x
        }
        return any(m["name"] not in blocked for m in self.active_members())

    @staticmethod
    def _kind(payload: dict) -> str:
        return str(payload.get("category") or payload.get("task_type") or "")

    def avg_seconds(self, m: dict, kind: str = "") -> Optional[float]:
        """Bilgisayarın bu tür görevlerdeki ortalama süresi; bu türü hiç yapmadıysa None (bir kez
        denensin). Yapım 17: DGX testing yapmamıştı, backend/database ortalaması (RAIF iş açılışı
        dahil) sayıldı ve testing hep Mac'e gitti. Tür verilmezse tüm görevler."""
        times = m.get("times") or {}
        samples = times.get(kind) if kind else [t for ts in times.values() for t in ts]
        return sum(samples) / len(samples) if samples else None

    def _previous(self, payload: dict) -> Optional[dict]:
        """Düzeltme görevi (inceleme geri göndermesi, S4-07 çakışma, yeniden deneme) ise ilk
        kodu yazan bilgisayar."""
        ctx = payload.get("context") if isinstance(payload.get("context"), dict) else {}
        prev = str(ctx.get("previous_agent") or "")
        if not prev.startswith(MEMBER_PREFIX):
            return None
        return self.members.get(clean_name(prev[len(MEMBER_PREFIX):]))

    def _lost(self, name: str, payload: dict) -> None:
        """Bilgisayarın bu görevi kaybettiğini kaydeder (kilit tutulurken çağrılır)."""
        task_id = payload.get("task_id")
        if task_id:
            self.lost_by.setdefault(task_id, set()).add(name)

    def accepts(self, m: dict, payload: dict) -> bool:
        """Bu bilgisayar bu görevi alabilir mi? Görevi daha önce kaybeden bilgisayar, görevi
        alabilecek başka bağlı bilgisayar varsa seçilmez (yalnız kendisi kaldıysa yine alır,
        yoksa görev sonsuza kadar beklerdi)."""
        if not self._accepts_kind(m, payload):
            return False
        excluded = self._excluded_names(payload)
        if m["name"] in excluded:
            return False
        lost = self.lost_by.get(payload.get("task_id")) or set()
        if m["name"] in lost:
            others = [o for o in self.members.values()
                      if o is not m and o["name"] not in lost and o["name"] not in excluded
                      and self._active(o)
                      and self._accepts_kind(o, payload) and self._accepts_fix(o, payload)]
            if others:
                return False
        return self._accepts_fix(m, payload)

    def _accepts_kind(self, m: dict, payload: dict) -> bool:
        """Yalnızca belirli türleri alan üye (RAIF DGX) başka türü ve sahte LLM görevini almaz."""
        if not m.get("kinds"):
            return True
        ctx = payload.get("context") if isinstance(payload.get("context"), dict) else {}
        return self._kind(payload) in m["kinds"] and ctx.get("llm") != "mock"

    def _accepts_fix(self, m: dict, payload: dict) -> bool:
        """Düzeltme görevi kuralı: düzeltme, ilk kodu yazan bilgisayara gider
        (bağlıysa; meşgulse sırada bekler). O bağlı değilse yalnızca en az onun kadar iyi
        modele gider. Tam denemede onaylanmış frontend'in düzeltmesi daha zayıf modele
        (gemma3) gitti, 3 denemede de bozuk HTML üretti ve frontend tamamen düştü."""
        prev = self._previous(payload)
        if prev is None:
            return True
        if self._active(prev):
            return m is prev
        weights = payload.get("weights")
        return self._score(m["skills"], weights) >= self._score(prev["skills"], weights)

    def pick(self, payload: dict) -> Optional[str]:
        """Boşta olan bilgisayarlardan göreve en uygun olanı seçer (kilit tutulurken çağrılır).

        Önce kalite: modelin göreve göre puanı. Puanı en iyiye SCORE_TOLERANCE kadar yakın
        olanlar aynı kalitede sayılır ve aralarından o tür görevi en hızlı bitiren seçilir
        (ör. qwen2.5-coder 79 ile gemma3 76: yavaş bilgisayar her backend işini almasın).
        Henüz süresi ölçülmemiş bilgisayar bir kez denenir (hızı öğrenilsin)."""
        idle = [m for m in self.members.values()
                if self._active(m) and self.is_idle(m) and self.accepts(m, payload)]
        if not idle:
            return None
        weights, kind = payload.get("weights"), self._kind(payload)
        # bu türe öncelikli üye (RAIF DGX: backend) boştaysa görev onundur: bilgisayarlar serin kalsın
        special = [m for m in idle if m.get("prefer") and kind in m["prefer"]]
        if special:
            idle = special
        else:
            # öncelikli üye, sırada kendi türünden bekleyen görev varken başka türü almaz
            # (yapım 16: DGX backend'i bitirip boşta kaldı; artık frontend/testing de alır ama
            # backend sıradayken onu frontend'e kaptırmamalı)
            idle = [m for m in idle if not (m.get("prefer") and any(
                t is not payload and self._kind(t) in m["prefer"] and self.accepts(m, t)
                for t in self.waiting))]
            if not idle:
                return None
        scored = [(self._score(m["skills"], weights), m) for m in idle]
        best = max(score for score, _ in scored)
        close = [(score, m) for score, m in scored if score >= best - SCORE_TOLERANCE]

        def key(item):
            score, m = item
            avg = self.avg_seconds(m, kind)
            return (0 if avg is None else 1, avg or 0.0, -score, m["done"], m["name"])
        return min(close, key=key)[1]["name"]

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
            running = m["running"]
            tasks = ([running] if running else []) + m["outbox"]
            m["running"], m["outbox"] = None, []
            agent_id = MEMBER_PREFIX + m["name"]
            requeued = []
            for payload in tasks:
                if payload is running:
                    self._lost(m["name"], payload)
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
            self.lost_by.pop(task_id, None)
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
        payload, from_queue, reserved = None, False, []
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
                    self._lost(name, lost)
                if m["running"] is None and not busy:
                    if m["outbox"]:
                        payload = m["outbox"].pop(0)
                    else:
                        payload, reserved = self._from_queue(m)
                        from_queue = payload is not None
                    if payload is not None:
                        m["running"], m["started"] = payload, self._clock()
        self._report_reclaimed(reclaimed)
        for task_title, other in (reserved if m is not None and not busy else []):
            self._event("run", f"Sıradaki '{task_title}' görevi boştakiler arasında en uygun "
                               f"bilgisayara ayrıldı: {other}", agent=MEMBER_PREFIX + other)
        if lost is not None:
            self._event("error", f"{name}: '{lost.get('title')}' görevinin sonucu Master'a ulaşmadı",
                        agent=MEMBER_PREFIX + name, task_id=lost.get("task_id"))
        return payload, from_queue

    def _from_queue(self, m: dict) -> tuple:
        """Ortak sıradan m'ye görev (kilit tutulurken çağrılır). Sıradaki her uygun görev için
        o an boşta olanlar arasından en uygun bilgisayar seçilir (pick): m ise görev ona verilir;
        başkasıysa görev yalnızca o bilgisayara ayrılır (outbox) ve m sıradaki görevlere bakar.
        Böylece aynı anda birden fazla bilgisayar boşsa görev ilk sorana değil en uygun olana,
        ve tek bir bilgisayara gider. Döndürür: (m'nin görevi ya da None, [(başlık, ayrılan)])."""
        reserved = []
        i = 0
        while i < len(self.waiting):
            task = self.waiting[i]
            if not self.accepts(m, task):
                i += 1
                continue
            best = self.pick(task) or m["name"]
            self.waiting.pop(i)
            if best == m["name"]:
                return task, reserved
            self.members[best]["outbox"].append(task)
            reserved.append((task.get("title"), best))
        return None, reserved

    def complete(self, name: str, task_id: str, ok: bool) -> None:
        name = clean_name(name.replace(MEMBER_PREFIX, "", 1))
        with self._lock:
            m = self.members.get(name)
            if m is None:
                return
            if m["running"] and m["running"].get("task_id") == task_id:
                if ok and m.get("started"):
                    kind = self._kind(m["running"])
                    times = m.setdefault("times", {}).setdefault(kind, [])
                    times.append(max(0.0, self._clock() - m["started"]))
                    del times[:-SPEED_SAMPLES]
                m["running"] = None
            if ok and task_id:
                self._reclaim_counts.pop(task_id, None)
                self._reclaim_excluded.pop(task_id, None)
                self.lost_by.pop(task_id, None)
            m["done" if ok else "failed"] += 1

    def give_back(self, name: str, task_id: str, reason: str = "") -> bool:
        """Üye görevi yapamadı (ör. RAIF işi başarısız): görev ortak sıranın başına döner ve
        başka bir bilgisayar alır; bu üye, başka bağlı bilgisayar varken aynı görevi bir daha
        almaz (lost_by)."""
        name = clean_name(str(name).replace(MEMBER_PREFIX, "", 1))
        with self._lock:
            m = self.members.get(name)
            payload = m["running"] if m and m["running"] and m["running"].get("task_id") == task_id else None
            if payload is not None:
                m["running"] = None
                m["failed"] += 1
                self._lost(name, payload)
                self.waiting.insert(0, payload)
        if payload is not None:
            self._event("error", f"{name}: '{payload.get('title')}' yapılamadı"
                                 f"{' (' + reason + ')' if reason else ''}; görev ekipteki başka "
                                 "bilgisayara verilecek", agent=MEMBER_PREFIX + name, task_id=task_id)
        return payload is not None

    def release(self, name: str, task_id: str) -> None:
        """Sonucu artık gerekmeyen (görevi başka bilgisayar bitirmiş) bilgisayarı serbest bırakır;
        biten/başarısız sayısına eklemez."""
        name = clean_name(str(name).replace(MEMBER_PREFIX, "", 1))
        with self._lock:
            m = self.members.get(name)
            if m and m["running"] and m["running"].get("task_id") == task_id:
                m["running"] = None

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
                    "kinds": m.get("kinds"),
                    "prefer": m.get("prefer"),
                    "status": ("busy" if (running or m["outbox"]) else "online") if active else "offline",
                    "current_task": ({"task_id": running.get("task_id"), "title": running.get("title"),
                                      "category": running.get("task_type") or running.get("category")}
                                     if running else None),
                    "queued": len(m["outbox"]),
                    "skills": dict(m["skills"]),
                    "measured": self.is_measured(m["model"]),
                    "avg_seconds": (round(self.avg_seconds(m), 1)
                                    if self.avg_seconds(m) is not None else None),
                    "done": m["done"], "failed": m["failed"],
                    "last_seen_seconds": round(now - m["last_seen"], 1) if m["last_seen"] else None,
                })
            return {"members": members, "waiting": len(self.waiting),
                    "active": sum(1 for x in members if x["status"] != "offline")}
