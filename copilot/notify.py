import requests

def _clean_header(val):
    if not val:
        return ""
    # Replace non-Latin-1 characters (like · or →) or strip newlines so urllib3 putheader never crashes
    return str(val).replace("\n", " ").replace("\r", " ").replace("·", "-").replace("→", "->").encode("latin-1", "ignore").decode("latin-1")

def send_ntfy(topic, title, body, priority="default", tags=""):
    if not topic:
        return False
    try:
        headers = {
            "Title": _clean_header(title),
            "Priority": _clean_header(priority),
            "Tags": _clean_header(tags),
        }
        r = requests.post(
            f"https://ntfy.sh/{topic}",
            data=str(body).encode("utf-8"),
            headers=headers,
            timeout=10,
        )
        r.raise_for_status()
        return True
    except Exception as e:
        print(f"[ntfy] Failed to send alert '{title}': {e}")
        return False
