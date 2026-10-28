def build_prompt(requirement):
    return f"""Sen bir yazılım proje yöneticisisin.
Aşağıdaki gereksinimi tam olarak 4 alt göreve böl: frontend, backend, database, testing.
Her kategori için bir görev olmalı.
Her alt görev için gereken yetenek ağırlıklarını da (coding, reasoning, context) belirle. Ağırlıklar 0-1 arası sayı olmalı ve toplamları 1 olmalıdır (ör. frontend görevi -> coding ağırlıklı, backend görevi -> reasoning + coding ağırlıklı).

SADECE şu JSON formatında cevap ver:
{{"tasks": [
  {{"category": "frontend", "title": "kısa başlık", "description": "açıklama", "priority": 1, "weights": {{"coding": 0.7, "reasoning": 0.2, "context": 0.1}}}},
  {{"category": "backend", "title": "kısa başlık", "description": "açıklama", "priority": 2, "weights": {{"coding": 0.4, "reasoning": 0.5, "context": 0.1}}}},
  {{"category": "database", "title": "kısa başlık", "description": "açıklama", "priority": 3, "weights": {{"coding": 0.2, "reasoning": 0.6, "context": 0.2}}}},
  {{"category": "testing", "title": "kısa başlık", "description": "açıklama", "priority": 4, "weights": {{"coding": 0.3, "reasoning": 0.5, "context": 0.2}}}}
]}}

Gereksinim: {requirement}
"""