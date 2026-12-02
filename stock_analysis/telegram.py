from __future__ import annotations

import requests


def send(token: str, chat_id: str, text: str, session: requests.Session | None = None) -> bool:
    ok, s = True, session or requests
    while text:
        chunk, text = (text, "") if len(text) <= 4000 else (text[:text.rfind("\n", 0, 4000)], text[text.rfind("\n", 0, 4000):].lstrip("\n"))
        try:
            r = s.post(f"https://api.telegram.org/bot{token}/sendMessage", timeout=20, json={
                "chat_id": chat_id, "text": chunk, "parse_mode": "HTML", "disable_web_page_preview": True})
            if r.status_code != 200:
                ok = False
                print(f"telegram send failed: HTTP {r.status_code} {r.text[:200]}")
        except requests.RequestException as e:
            ok = False
            print(f"telegram send failed: {type(e).__name__}")          # never print the URL (token)
    return ok
