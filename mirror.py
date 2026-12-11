import json
import os
import re
import sys
import urllib.error
import urllib.request
import xml.etree.ElementTree as ET
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from html import unescape
from html.parser import HTMLParser
from pathlib import Path

SOURCE_HANDLE = "Ligne4_RATP"
BLUESKY_HANDLE = os.environ.get("BLUESKY_HANDLE") or "ligne4-mirroir.bsky.social"
APP_PASSWORD = os.environ.get("BLUESKY_APP_PASSWORD")
STATE_PATH = Path("state.json")
RSS_URL = f"https://fxtwitter.com/{SOURCE_HANDLE}/feed.xml"
BSKY_API = "https://bsky.social/xrpc"
USER_AGENT = "Mozilla/5.0 (compatible; ligne4-miroir/1.0)"


class TextExtractor(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.parts = []

    def handle_starttag(self, tag, attrs):
        if tag in ("p", "br", "div", "li"):
            self.parts.append("\n")

    def handle_endtag(self, tag):
        if tag in ("p", "div", "li"):
            self.parts.append("\n")

    def handle_data(self, data):
        self.parts.append(data)

    def get_text(self):
        text = "".join(self.parts)
        lines = [re.sub(r"\s+", " ", line).strip() for line in text.splitlines()]
        return "\n".join(line for line in lines if line).strip()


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


def rss_item_text(item):
    description = item.findtext("description") or ""
    if description:
        parser = TextExtractor()
        parser.feed(unescape(description))
        text = parser.get_text()
        if text:
            return text

    title = item.findtext("title") or ""
    return unescape(title).strip()


def fetch_recent_posts():
    request = urllib.request.Request(
        RSS_URL,
        headers={
            "User-Agent": USER_AGENT,
            "Accept": "application/rss+xml, application/xml, text/xml",
        },
    )
    raw = None
    last_error = None
    for attempt in range(1, 4):
        try:
            with urllib.request.urlopen(request, timeout=30) as response:
                raw = response.read()
            print(f"Flux RSS récupéré avec succès (tentative {attempt}/3).")
            break
        except urllib.error.HTTPError as exc:
            detail = exc.read().decode("utf-8", "replace")
            last_error = RuntimeError(
                f"HTTP {exc.code} sur le flux RSS : {detail[:500]}"
            )
            if exc.code not in (500, 502, 503, 504) or attempt == 3:
                raise last_error from exc
            print(f"Erreur serveur FxTwitter HTTP {exc.code}, nouvelle tentative dans {attempt * 10} secondes...")
            import time
            time.sleep(attempt * 10)
        except (urllib.error.URLError, TimeoutError) as exc:
            last_error = RuntimeError(f"Erreur réseau sur le flux RSS : {exc}")
            if attempt == 3:
                raise last_error from exc
            print(f"Erreur réseau, nouvelle tentative dans {attempt * 10} secondes...")
            import time
            time.sleep(attempt * 10)

    if raw is None:
        raise last_error or RuntimeError("Impossible de récupérer le flux RSS.")

    try:
        root = ET.fromstring(raw)
    except ET.ParseError as exc:
        raise RuntimeError(f"Le flux FxTwitter n'est pas un XML RSS valide : {exc}") from exc

    channel = root.find("channel")
    if channel is None:
        raise RuntimeError("Le flux FxTwitter ne contient pas de canal RSS.")

    posts = []
    for item in channel.findall("item"):
        link = (item.findtext("link") or item.findtext("guid") or "").strip()
        match = re.search(r"/status/(\d+)", link)
        if not match:
            guid = (item.findtext("guid") or "").strip()
            match = re.search(r"(\d{10,})", guid)
        if not match:
            continue

        post_text = rss_item_text(item)
        if not post_text:
            continue

        pub_date = item.findtext("pubDate") or ""
        try:
            created_timestamp = parsedate_to_datetime(pub_date).timestamp()
        except (TypeError, ValueError, OverflowError):
            created_timestamp = 0

        posts.append({
            "id": match.group(1),
            "text": post_text,
            "created_timestamp": created_timestamp,
        })

    if not posts:
        raise RuntimeError("Le flux RSS FxTwitter est accessible, mais aucune publication exploitable n'a été trouvée.")

    print(f"{len(posts)} publication(s) récupérée(s) depuis le flux RSS FxTwitter.")
    print(f"Dernière mise à jour du flux : {channel.findtext('lastBuildDate') or 'non précisée'}.")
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
