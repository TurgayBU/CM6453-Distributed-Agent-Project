def build_prompt(requirement):
    return f"""Sen bir yazılım proje yöneticisisin.
Aşağıdaki gereksinimi tam olarak 4 alt göreve böl: frontend, backend, database, testing.
Her kategori için bir görev olmalı.

SADECE şu JSON formatında cevap ver:
{{"tasks": [
  {{"category": "frontend", "title": "kısa başlık", "description": "açıklama", "priority": 1}},
  {{"category": "backend", "title": "kısa başlık", "description": "açıklama", "priority": 2}},
  {{"category": "database", "title": "kısa başlık", "description": "açıklama", "priority": 3}},
  {{"category": "testing", "title": "kısa başlık", "description": "açıklama", "priority": 4}}
]}}

Gereksinim: {requirement}
"""