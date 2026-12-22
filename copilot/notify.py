import requests
from copilot.config import NTFY_HOST

def send_ntfy(topic, title, message, priority="default", tags="mag"):
    if topic and "YOUR_SECRET" not in topic:
        requests.post(
            f"https://{NTFY_HOST}/{topic}",
            data=message.encode("utf-8"),
            headers={"Title": title, "Priority": priority, "Tags": tags},
            timeout=10,
        )
