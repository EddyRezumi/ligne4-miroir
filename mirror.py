import json
import os
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

SOURCE_HANDLE = "Ligne4_RATP"
BLUESKY_HANDLE = os.environ.get("BLUESKY_HANDLE") or "ligne4-mirroir.bsky.social"
APP_PASSWORD = os.environ.get("BLUESKY_APP_PASSWORD")
TWITTERAPI_IO_KEY = os.environ.get("TWITTERAPI_IO_KEY")
STATE_PATH = Path("state.json")
TWITTER_API = "https://api.twitterapi.io/twitter/tweet/advanced_search"
BSKY_API = "https://bsky.social/xrpc"
USER_AGENT = "Mozilla/5.0 (compatible; ligne4-miroir/1.0)"
INITIAL_LOOKBACK_SECONDS = 24 * 60 * 60
OVERLAP_SECONDS = 5 * 60
MAX_SEARCH_PAGES = 10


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


def parse_created_at(value):
    if not value:
        return 0
    try:
        return int(datetime.strptime(value, "%a %b %d %H:%M:%S %z %Y").timestamp())
    except (TypeError, ValueError, OverflowError):
        try:
            return int(datetime.fromisoformat(value.replace("Z", "+00:00")).timestamp())
        except (TypeError, ValueError, OverflowError):
            return 0


def fetch_recent_posts(since_timestamp):
    if not TWITTERAPI_IO_KEY:
        raise RuntimeError("Le secret TWITTERAPI_IO_KEY n'est pas configuré dans GitHub.")

    query = f"from:{SOURCE_HANDLE} -filter:replies since_time:{int(since_timestamp)}"
    cursor = None
    posts_by_id = {}

    for page_number in range(1, MAX_SEARCH_PAGES + 1):
        params = {"query": query, "queryType": "Latest"}
        if cursor:
            params["cursor"] = cursor
        url = TWITTER_API + "?" + urllib.parse.urlencode(params)
        request = urllib.request.Request(
            url,
            headers={
                "X-API-Key": TWITTERAPI_IO_KEY,
                "Accept": "application/json",
                "User-Agent": USER_AGENT,
            },
        )

        response_data = None
        for attempt in range(1, 4):
            try:
                with urllib.request.urlopen(request, timeout=30) as response:
                    response_data = json.loads(response.read().decode("utf-8"))
                break
            except urllib.error.HTTPError as exc:
                detail = exc.read().decode("utf-8", "replace")
                if exc.code == 429 and attempt < 3:
                    delay = attempt * 5
                    print(f"Limitation API HTTP 429, nouvelle tentative dans {delay}s.")
                    time.sleep(delay)
                    continue
                raise RuntimeError(
                    f"TwitterAPI.io HTTP {exc.code}: {detail[:500]}"
                ) from exc
            except (urllib.error.URLError, TimeoutError) as exc:
                if attempt < 3:
                    delay = attempt * 5
                    print(f"Erreur réseau TwitterAPI.io, nouvelle tentative dans {delay}s.")
                    time.sleep(delay)
                    continue
                raise RuntimeError(f"Erreur réseau TwitterAPI.io : {exc}") from exc

        if response_data is None:
            raise RuntimeError("TwitterAPI.io n'a retourné aucune réponse exploitable.")
        if response_data.get("status") == "error":
            raise RuntimeError(
                f"Erreur API TwitterAPI.io : {response_data.get('msg', 'raison inconnue')}"
            )

        tweets = response_data.get("tweets") or []
        if not isinstance(tweets, list):
            raise RuntimeError("Réponse TwitterAPI.io inattendue : 'tweets' n'est pas une liste.")

        print(f"Page API {page_number} : {len(tweets)} publication(s).")
        for tweet in tweets:
            tweet_id = str(tweet.get("id") or "")
            text = (tweet.get("text") or "").strip()
            author = (tweet.get("author") or {}).get("userName", "")
            if not tweet_id or not text:
                continue
            if author and author.lower() != SOURCE_HANDLE.lower():
                continue
            if tweet.get("isReply"):
                continue

            posts_by_id[tweet_id] = {
                "id": tweet_id,
                "text": text,
                "created_timestamp": parse_created_at(tweet.get("createdAt")),
            }

        has_next_page = bool(response_data.get("has_next_page"))
        next_cursor = response_data.get("next_cursor")
        if not has_next_page or not next_cursor or not tweets:
            break
        cursor = next_cursor
    else:
        raise RuntimeError(
            f"La recherche dépasse {MAX_SEARCH_PAGES} pages ; arrêt de sécurité pour éviter une récupération incomplète."
        )

    posts = list(posts_by_id.values())
    print(f"Total : {len(posts)} publication(s) exploitable(s) récupérée(s).")
    return posts


def load_state():
    if not STATE_PATH.exists():
        return {"initialized": False, "seen_ids": [], "last_checked_timestamp": 0}
    state = json.loads(STATE_PATH.read_text(encoding="utf-8"))
    state.setdefault("initialized", False)
    state.setdefault("seen_ids", [])
    state.setdefault("last_checked_timestamp", 0)
    return state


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
    state = load_state()
    now = int(time.time())

    if not state.get("initialized"):
        since_timestamp = now - INITIAL_LOOKBACK_SECONDS
        print("Première exécution : initialisation sans publication Bluesky.")
    else:
        previous_check = int(state.get("last_checked_timestamp") or now)
        since_timestamp = max(0, previous_check - OVERLAP_SECONDS)
        print(
            "Recherche incrémentale depuis "
            + datetime.fromtimestamp(since_timestamp, timezone.utc).isoformat()
        )

    posts = fetch_recent_posts(since_timestamp)
    seen = set(str(post_id) for post_id in state.get("seen_ids", []))

    if not state.get("initialized"):
        seen.update(str(post["id"]) for post in posts)
        state["seen_ids"] = sorted(seen)
        state["initialized"] = True
        state["last_checked_timestamp"] = now
        save_state(state)
        print(
            f"Initialisation terminée : {len(posts)} publication(s) enregistrée(s), "
            "sans les republier sur Bluesky."
        )
        return

    new_posts = [post for post in posts if str(post["id"]) not in seen]
    new_posts.sort(key=lambda post: post.get("created_timestamp", 0))

    if new_posts:
        session = bluesky_session()
        for post in new_posts:
            publish_to_bluesky(session, post)
            seen.add(str(post["id"]))
            state["seen_ids"] = sorted(seen)
            save_state(state)
    else:
        print("Aucune nouvelle publication.")

    state["seen_ids"] = sorted(seen)
    state["last_checked_timestamp"] = now
    save_state(state)
    print(f"Vérification terminée : {len(new_posts)} nouvelle(s) publication(s) relayée(s).")


if __name__ == "__main__":
    try:
        main()
    except Exception as exc:
        print(f"ERREUR : {exc}", file=sys.stderr)
        sys.exit(1)
