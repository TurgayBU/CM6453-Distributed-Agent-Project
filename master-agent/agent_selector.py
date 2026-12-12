import logging
from dataclasses import dataclass, field
from typing import Any, Optional

logger = logging.getLogger(__name__)

# Örnek yetenek profilleri (0-100). Gerçek değerler S1-07 / Sprint 2'de belirlenecek.
AGENT_PROFILES = [
    {"name": "frontend-agent", "category": "frontend", "status": "online", "coding": 75, "reasoning": 60, "context": 70},
    {"name": "backend-agent", "category": "backend", "status": "online", "coding": 85, "reasoning": 70, "context": 65},
    {"name": "database-agent", "category": "database", "status": "online", "coding": 70, "reasoning": 85, "context": 60},
    {"name": "testing-agent", "category": "testing", "status": "online", "coding": 70, "reasoning": 80, "context": 65},
    {"name": "integration-agent", "category": "integration", "status": "online", "coding": 70, "reasoning": 80, "context": 70},
]

# Her kategorinin hangi yeteneğe ne kadar ihtiyacı var (geriye dönük uyumluluk)
CATEGORY_NEEDS = {
    "frontend": {"coding": 70, "reasoning": 40, "context": 50},
    "backend": {"coding": 80, "reasoning": 60, "context": 60},
    "database": {"coding": 60, "reasoning": 80, "context": 50},
    "testing": {"coding": 65, "reasoning": 75, "context": 60},
    "integration": {"coding": 50, "reasoning": 80, "context": 70},
}

# Varsayılan yetenek ağırlıkları (S2-04)
DEFAULT_WEIGHTS = {"dominant": 0.70, "other": 0.15}


@dataclass
class SelectionResult:
    """Ajan seçim sonucu veri modeli."""
    agent_id: Optional[str]
    score: float
    reason: str
    candidates: list[dict] = field(default_factory=list)

    def __getitem__(self, item: str) -> Any:
        # Geriye dönük uyumluluk: eski testlerin/çağrıcıların res["name"] erişimi için
        if item in ("name", "agent_name", "agent_id"):
            return self.agent_id
        if item == "score":
            return self.score
        if item == "reason":
            return self.reason
        if item == "candidates":
            return self.candidates
        raise KeyError(item)

    def get(self, item: str, default: Any = None) -> Any:
        try:
            return self[item]
        except KeyError:
            return default


def score(profile: dict, needs: dict) -> float:
    """Ajanın yetenekleri, görevin ihtiyaçlarına ne kadar uyuyor? (geriye dönük uyumluluk)"""
    toplam = sum(needs.values())
    return sum(profile[k] * w for k, w in needs.items()) / toplam


def get_weights(task_type: str, config: Any = None) -> dict[str, float]:
    """Ağırlıkları config'ten alır, yoksa varsayılan (0.70 / 0.15 / 0.15) değerlere döner."""
    weights_setting = None
    if config is not None:
        if isinstance(config, dict):
            weights_setting = config.get("AGENT_SELECTION_WEIGHTS") or config.get("SKILL_WEIGHTS")
        else:
            weights_setting = getattr(config, "AGENT_SELECTION_WEIGHTS", None) or getattr(config, "SKILL_WEIGHTS", None)

    if isinstance(weights_setting, dict):
        if "dominant" in weights_setting and "other" in weights_setting:
            dom = float(weights_setting["dominant"])
            oth = float(weights_setting["other"])
            return {
                k: dom if k == task_type else oth
                for k in ("coding", "reasoning", "context")
            }
        if task_type in weights_setting and isinstance(weights_setting[task_type], dict):
            return {
                k: float(weights_setting[task_type].get(k, 0.0))
                for k in ("coding", "reasoning", "context")
            }

    # Varsayılan fallback
    dom = DEFAULT_WEIGHTS["dominant"]
    oth = DEFAULT_WEIGHTS["other"]
    return {
        k: dom if k == task_type else oth
        for k in ("coding", "reasoning", "context")
    }


SKILLS = ("coding", "reasoning", "context")


def normalize_weights(weights: Any) -> Optional[dict[str, float]]:
    """S2-03 ağırlıklarını doğrular; geçersiz/boşsa None döner (varsayılana düşülür)."""
    if not isinstance(weights, dict) or not weights:
        return None
    result = {}
    for k in SKILLS:
        v = weights.get(k, 0.0)
        if isinstance(v, bool) or not isinstance(v, (int, float)) or v < 0:
            return None
        result[k] = float(v)
    if any(k not in SKILLS for k in weights) or sum(result.values()) <= 0:
        return None
    return result


def dominant_skill(weights: dict[str, float]) -> str:
    """En yüksek ağırlıklı yetenek (eşitlikte SKILLS sırası)."""
    return max(SKILLS, key=lambda k: (weights.get(k, 0.0), -SKILLS.index(k)))


def _extract_agent_info(agent: Any) -> Optional[dict]:
    """Ajan nesnesi (dict veya AgentProfile) geçerli ve online ise ayrıştırır; değilse None döner."""
    if agent is None:
        return None

    # agent_id / name
    agent_id = getattr(agent, "agent_id", None)
    if agent_id is None and isinstance(agent, dict):
        agent_id = agent.get("agent_id") or agent.get("name") or agent.get("agent_name")
    if not agent_id:
        return None

    # category / role
    category = getattr(agent, "category", None)
    if category is None and isinstance(agent, dict):
        category = agent.get("category") or agent.get("role")

    # status
    status = getattr(agent, "status", None)
    if status is None and isinstance(agent, dict):
        status = agent.get("status", "online")
    if not status or str(status).strip().lower() != "online":
        return None

    # skills
    raw_skills = getattr(agent, "skills", None)
    if raw_skills is None and isinstance(agent, dict):
        raw_skills = agent.get("skills") if "skills" in agent and isinstance(agent["skills"], dict) else agent

    if not isinstance(raw_skills, dict):
        return None

    skills = {}
    for skill_name in ("coding", "reasoning", "context"):
        val = raw_skills.get(skill_name)
        if val is None or not isinstance(val, (int, float)):
            return None
        if val < 0 or val > 100:
            return None
        skills[skill_name] = float(val)

    return {
        "agent_id": str(agent_id),
        "category": str(category) if category else None,
        "status": str(status),
        "skills": skills,
        "raw_agent": agent,
    }


def calculate_weighted_score(skills: dict[str, float], weights: dict[str, float]) -> float:
    """Yetenek puanlarının ağırlıklı toplamını hesaplar."""
    total = sum(skills.get(k, 0.0) * weights.get(k, 0.0) for k in ("coding", "reasoning", "context"))
    return round(total, 4)


def _resolve_weights(task_type: str, config: Any = None, weights: Optional[dict] = None):
    task_weights = normalize_weights(weights)
    if task_weights is not None:
        return task_weights, dominant_skill(task_weights)
    return get_weights(task_type, config=config), task_type


def _score_candidates(candidates: list[dict], weights: dict[str, float]) -> list[dict]:
    scored = [
        {
            "agent_id": cand["agent_id"],
            "score": calculate_weighted_score(cand["skills"], weights),
            "skills": cand["skills"],
            "category": cand["category"],
            "raw_agent": cand["raw_agent"],
        }
        for cand in candidates
    ]
    # Deterministik sıralama: en yüksek puan, eşitlikte agent_id alfabetik
    scored.sort(key=lambda x: (-x["score"], str(x["agent_id"])))
    return scored


def select_agent(
    category: str,
    task_type: str = "coding",
    agents: Optional[list] = None,
    profiles: Optional[list] = None,
    config: Any = None,
    needs: Any = None,
    weights: Optional[dict] = None,
    exclude: Optional[Any] = None,
) -> SelectionResult:
    """Görev kategorisi ve yetenek tipine göre en uygun ajanı seçer.

    `weights` verilirse (S2-03'ün break_down çıktısındaki görev bazlı yetenek
    ağırlıkları, ör. {"coding": 0.7, "reasoning": 0.2, "context": 0.1}) puanlama
    doğrudan bu ağırlıklarla yapılır; verilmezse `task_type` baskın yetenek
    kabul edilip config/varsayılan ağırlıklar (0.70 / 0.15 / 0.15) kullanılır.

    Akış: ele -> puanla -> sırala -> seç.
    Uygun aday bulunamazsa istisna fırlatmaz; agent_id=None döner.
    """
    candidate_list = agents if agents is not None else profiles
    if candidate_list is None:
        candidate_list = AGENT_PROFILES

    weights, task_type = _resolve_weights(task_type, config=config, weights=weights)
    excluded = {str(x) for x in (exclude or ())}

    # 1. Eleme
    valid_candidates = []
    for a in candidate_list:
        info = _extract_agent_info(a)
        if not info or info["agent_id"] in excluded:
            continue
        if category and info["category"] and info["category"] != category:
            continue
        valid_candidates.append(info)

    if not valid_candidates:
        reason = f"'{category}' kategorisi ve '{task_type}' görevi için uygun (online ve geçerli skorlu) aday bulunamadı."
        logger.warning(reason)
        return SelectionResult(agent_id=None, score=0.0, reason=reason, candidates=[])

    # 2-4. Puanlama, sıralama ve seçim
    scored_candidates = _score_candidates(valid_candidates, weights)
    best = scored_candidates[0]
    reason = (
        f"{best['agent_id']} seçildi (skor: {best['score']}, "
        f"görev tipi: {task_type}, kategori: {category})."
    )
    logger.info(reason)

    return SelectionResult(
        agent_id=best["agent_id"],
        score=best["score"],
        reason=reason,
        candidates=scored_candidates,
    )


def select_fallback(
    category: str,
    task_type: str = "coding",
    agents: Optional[list] = None,
    config: Any = None,
    weights: Optional[dict] = None,
    exclude: Optional[Any] = None,
    prefer_same_category: bool = True,
    allow_cross: bool = True,
    min_score: float = 0.0,
) -> SelectionResult:
    """S4-06: Başarısız görev için daha önce denenmemiş en uygun yedek ajanı seçer.

    Önce aynı kategorideki çevrimiçi adaylara bakar; yoksa ve `allow_cross`
    True ise diğer kategorilerdeki adayları görevin ağırlıklarına göre puanlar.
    """
    candidate_list = agents if agents is not None else AGENT_PROFILES

    if prefer_same_category:
        same = select_agent(
            category=category,
            task_type=task_type,
            agents=candidate_list,
            config=config,
            weights=weights,
            exclude=exclude,
        )
        if same.agent_id is not None:
            return same

    if not allow_cross:
        reason = f"'{category}' kategorisi için yedek ajan bulunamadı."
        logger.warning(reason)
        return SelectionResult(agent_id=None, score=0.0, reason=reason, candidates=[])

    resolved_weights, task_type = _resolve_weights(task_type, config=config, weights=weights)
    excluded = {str(x) for x in (exclude or ())}

    cross_candidates = []
    for a in candidate_list:
        info = _extract_agent_info(a)
        if not info or info["agent_id"] in excluded:
            continue
        cross_candidates.append(info)

    scored = [
        c for c in _score_candidates(cross_candidates, resolved_weights)
        if min_score <= 0 or c["score"] >= min_score
    ]
    if not scored:
        reason = f"'{category}' görevi için aktarılacak uygun yedek ajan bulunamadı."
        logger.warning(reason)
        return SelectionResult(agent_id=None, score=0.0, reason=reason, candidates=[])

    best = scored[0]
    reason = (
        f"{best['agent_id']} seçildi (kategori dışı: {best['category'] or '?'} → {category}, "
        f"skor: {best['score']})."
    )
    logger.info(reason)
    return SelectionResult(
        agent_id=best["agent_id"],
        score=best["score"],
        reason=reason,
        candidates=scored,
    )