import json
import os
import re
import sys
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from pathlib import Path

SOURCE_HANDLE = "Ligne4_RATP"
BLUESKY_HANDLE = os.environ.get("BLUESKY_HANDLE") or "ligne4-mirroir.bsky.social"
APP_PASSWORD = os.environ.get("BLUESKY_APP_PASSWORD")
STATE_PATH = Path("state.json")
FX_API = "https://api.fxtwitter.com"
BSKY_API = "https://bsky.social/xrpc"
USER_AGENT = "Mozilla/5.0 (compatible; ligne4-miroir/1.0)"


def request_json(url, payload=None, headers=None):
    data = None if payload is None else json.dumps(payload).encode("utf-8")
    request_headers = {"User-Agent": USER_AGENT, "Accept": "application/json"}
    if data is not None:
        request_headers["Content-Type"] = "application/json"
    if headers:
        request_headers.update(headers)
    request = urllib.request.Request(url, data=data, headers=request_headers)
    try:
        with urllib.request.urlopen(request, timeout=30) as response:
            raw = response.read()
            return json.loads(raw.decode("utf-8")) if raw else {}
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode("utf-8", "replace")
        raise RuntimeError(f"HTTP {exc.code} sur {url}: {detail[:500]}") from exc


def fetch_recent_posts():
    page_url = f"https://x.com/{SOURCE_HANDLE}"
    request = urllib.request.Request(
        page_url,
        headers={"User-Agent": USER_AGENT, "Accept": "text/html"},
    )
    try:
        with urllib.request.urlopen(request, timeout=30) as response:
            html = response.read().decode("utf-8", "replace")
    except Exception as exc:
        raise RuntimeError(f"Impossible de lire la page X : {exc}") from exc

    ids = list(dict.fromkeys(re.findall(
        rf"/{re.escape(SOURCE_HANDLE)}/status/(\d+)", html
    )))
    if not ids:
        raise RuntimeError("Aucun identifiant de publication trouvé sur X : synchronisation annulée.")

    posts = []
    for post_id in ids[:30]:
        payload = request_json(f"{FX_API}/{SOURCE_HANDLE}/status/{post_id}")
        tweet = payload.get("tweet") or {}
        author = tweet.get("author") or {}
        author_handle = (author.get("screen_name") or author.get("username") or "").lower()
        if author_handle and author_handle != SOURCE_HANDLE.lower():
            continue

        post_text = (tweet.get("text") or tweet.get("full_text") or "").strip()
        if not post_text:
            continue

        timestamp = tweet.get("created_timestamp")
        if not timestamp and tweet.get("created_at"):
            try:
                timestamp = parsedate_to_datetime(tweet["created_at"]).timestamp()
            except (TypeError, ValueError, OverflowError):
                timestamp = 0

        posts.append({
            "id": str(tweet.get("id") or post_id),
            "text": post_text,
            "created_timestamp": float(timestamp or 0),
        })

    if not posts:
        raise RuntimeError("Aucune publication récupérée via FxTwitter : synchronisation annulée.")
    return posts


def load_state():
    if not STATE_PATH.exists():
        return {"initialized": False, "seen_ids": []}
    return json.loads(STATE_PATH.read_text(encoding="utf-8"))


def save_state(state):
    STATE_PATH.write_text(
        json.dumps(state, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )


def bluesky_session():
    if not APP_PASSWORD:
        raise RuntimeError("Le secret BLUESKY_APP_PASSWORD n'est pas configuré dans GitHub.")
    return request_json(
        f"{BSKY_API}/com.atproto.server.createSession",
        {"identifier": BLUESKY_HANDLE, "password": APP_PASSWORD},
    )


def publish_to_bluesky(session, post):
    post_id = str(post["id"])
    post_text = post["text"].strip()
    source_url = f"https://x.com/{SOURCE_HANDLE}/status/{post_id}"

    # Bluesky limite le texte d'un post à 300 graphèmes.
    if len(post_text) > 300:
        post_text = post_text[:297].rstrip() + "…"

    created_at = (
        datetime.fromtimestamp(post["created_timestamp"], timezone.utc)
        .isoformat(timespec="milliseconds").replace("+00:00", "Z")
        if post.get("created_timestamp")
        else datetime.now(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")
    )

    record = {
        "$type": "app.bsky.feed.post",
        "text": post_text,
        "createdAt": created_at,
        "embed": {
            "$type": "app.bsky.embed.external",
            "external": {
                "uri": source_url,
                "title": "Publication originale sur X",
                "description": f"Source : @{SOURCE_HANDLE}",
            },
        },
    }
    headers = {"Authorization": f"Bearer {session['accessJwt']}"}
    result = request_json(
        f"{BSKY_API}/com.atproto.repo.createRecord",
        {
            "repo": session["did"],
            "collection": "app.bsky.feed.post",
            "record": record,
        },
        headers=headers,
    )
    print(f"Publication Bluesky créée pour le post X {post_id}: {result.get('uri', '')}")


def main():
    posts = fetch_recent_posts()
    state = load_state()
    seen = set(state.get("seen_ids", []))

    if not state.get("initialized"):
        state["seen_ids"] = sorted(seen | {str(p["id"]) for p in posts})
        state["initialized"] = True
        save_state(state)
        print(f"Initialisation terminée : {len(posts)} publications existantes enregistrées, sans les republier.")
        return

    new_posts = [p for p in posts if str(p["id"]) not in seen]
    new_posts.sort(key=lambda p: p.get("created_timestamp", 0))

    if not new_posts:
        print("Aucune nouvelle publication.")
        return

    session = bluesky_session()
    for post in new_posts:
        publish_to_bluesky(session, post)
        seen.add(str(post["id"]))
        state["seen_ids"] = sorted(seen)
        save_state(state)

    print(f"Terminé : {len(new_posts)} nouvelle(s) publication(s) relayée(s).")


if __name__ == "__main__":
    try:
        main()
    except Exception as exc:
        print(f"ERREUR : {exc}", file=sys.stderr)
        sys.exit(1)
