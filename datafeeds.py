"""Phone alerts for the online bot (the one function swingbot.event uses): https://ntfy.sh/<topic>."""
import requests


def push_ntfy(topic, title, message):
    if not topic:
        return False
    try:
        requests.post(f"https://ntfy.sh/{topic}", data=message.encode("utf-8"), headers={"Title": title}, timeout=15)
        return True
    except Exception:
        return False
