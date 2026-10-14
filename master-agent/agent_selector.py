# Örnek yetenek profilleri (0-100). Gerçek değerler S1-07 / Sprint 2'de belirlenecek.
AGENT_PROFILES = [
    {"name": "frontend-agent", "category": "frontend", "coding": 75, "reasoning": 60, "context": 70},
    {"name": "backend-agent", "category": "backend", "coding": 85, "reasoning": 70, "context": 65},
    {"name": "database-agent", "category": "database", "coding": 70, "reasoning": 85, "context": 60},
    {"name": "testing-agent", "category": "testing", "coding": 70, "reasoning": 80, "context": 65},
]

# Her kategorinin hangi yeteneğe ne kadar ihtiyacı var (ağırlık)
CATEGORY_NEEDS = {
    "frontend": {"coding": 70, "reasoning": 40, "context": 50},
    "backend": {"coding": 80, "reasoning": 60, "context": 60},
    "database": {"coding": 60, "reasoning": 80, "context": 50},
    "testing": {"coding": 65, "reasoning": 75, "context": 60},
}


def score(profile, needs):
    """Ajanın yetenekleri, görevin ihtiyaçlarına ne kadar uyuyor? (ağırlıklı ortalama)"""
    toplam = sum(needs.values())
    return sum(profile[k] * w for k, w in needs.items()) / toplam


def select_agent(category, profiles=AGENT_PROFILES, needs=CATEGORY_NEEDS):
    """Kategoriye uyan adaylar arasından en yüksek puanlı ajanı döndürür."""
    adaylar = [p for p in profiles if p["category"] == category]
    if not adaylar:
        raise ValueError(f"'{category}' için aday ajan yok")
    return max(adaylar, key=lambda p: score(p, needs[category]))