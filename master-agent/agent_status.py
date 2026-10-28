import requests


def check_agent(base_url, timeout=3):
    """Ajanın GET /heartbeat adresini yoklar (S2-06).

    S2-08 ile ajanlar HEARTBEAT mesajında kendi durumlarını ("online" / "busy")
    bildirir; mesaj okunabiliyorsa o durum kullanılır, okunamıyorsa 200 yanıtı
    "online" sayılır. Yanıt yoksa veya hata varsa "offline".
    """
    try:
        r = requests.get(f"{base_url}/heartbeat", timeout=timeout)
    except requests.RequestException:
        return "offline"
    if r.status_code != 200:
        return "offline"
    try:
        data = r.json()
    except ValueError:
        return "online"
    if isinstance(data, dict) and data.get("status") in ("online", "busy"):
        return data["status"]
    return "online"


def update_status(conn, agent_name, status):
    conn.execute("UPDATE agents SET status = ? WHERE agent_name = ?", (status, agent_name))
    conn.commit()


def refresh_all(conn, urls):
    sonuc = {}
    for name, url in urls.items():
        sonuc[name] = check_agent(url)
        update_status(conn, name, sonuc[name])
    return sonuc


def mark_busy(conn, agent_name):
    update_status(conn, agent_name, "busy")


def mark_online(conn, agent_name):
    update_status(conn, agent_name, "online")
