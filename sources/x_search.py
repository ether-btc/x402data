"""TwitterAPI.io advanced search request and response schema."""
import json
from urllib.parse import quote, urlencode

URL = "https://api.twitterapi.io/x402/twitter/tweet/advanced_search"


def request_url(query, cursor):
    params = {"query": query, "queryType": "Latest"}
    if cursor:
        params["cursor"] = cursor
    return f"{URL}?{urlencode(params, quote_via=quote)}"


def page(body):
    payload = json.loads(body)
    tweets = payload["tweets"]
    has_next = payload["has_next_page"]
    cursor = payload["next_cursor"]
    if not isinstance(tweets, list) or type(has_next) is not bool:
        raise ValueError("invalid tweets or has_next_page")
    if (not isinstance(cursor, str) or (has_next and not cursor.strip())
            or (not has_next and cursor != "")):
        raise ValueError("invalid next_cursor")
    posts = []
    for tweet in tweets:
        if not isinstance(tweet["id"], str) or not tweet["id"]:
            raise ValueError("invalid post id")
        if not isinstance(tweet["text"], str):
            raise ValueError("invalid post text")
        posts.append({key: tweet[key] for key in (
            "id", "text", "url", "createdAt", "author", "likeCount", "retweetCount",
            "replyCount", "quoteCount", "viewCount", "bookmarkCount", "lang",
        ) if key in tweet})
    return posts, cursor if has_next else None


def unique_page(body, seen_ids):
    posts, cursor = page(body)
    ids = {post["id"] for post in posts}
    if (ids and not ids - seen_ids) or (not ids and cursor is not None):
        raise ValueError("page contains no new posts")
    seen_ids.update(ids)
    return posts, cursor
