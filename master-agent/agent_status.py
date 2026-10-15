import requests


def check_agent(base_url, timeout=3):
    try:
        r = requests.get(f"{base_url}/heartbeat", timeout=timeout)
        return "online" if r.status_code == 200 else "offline"
    except requests.RequestException:
        return "offline"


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