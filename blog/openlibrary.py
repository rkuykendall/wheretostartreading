"""Book cover lookup via Open Library, used when PA-API can't supply one.

Most ASINs on the site are ISBN-10s, which Open Library indexes. Covers are
served by numeric cover ID (covers.openlibrary.org/b/id/...), which is not
rate limited, unlike lookups by ISBN.
"""

import re
from typing import Dict, Optional

RE_ISBN10 = re.compile(r"^[0-9]{9}[0-9X]$")
COVER_URL = "https://covers.openlibrary.org/b/id/{id}-{size}.jpg"
USER_AGENT = "wtsr-covers/1.0 (https://wheretostartreading.com)"


def fetch_openlibrary_images(asin: str) -> Optional[Dict[str, str]]:
    if not RE_ISBN10.match(asin):
        return None
    try:
        import requests  # type: ignore

        resp = requests.get(
            f"https://openlibrary.org/isbn/{asin}.json",
            headers={"user-agent": USER_AGENT, "accept": "application/json"},
            timeout=5,
        )
        if resp.status_code != 200:
            return None
        data = resp.json()
    except Exception:
        return None

    cover_ids = [c for c in data.get("covers") or [] if isinstance(c, int) and c > 0]
    if not cover_ids:
        return None
    cover_id = cover_ids[0]
    return {
        "title": data.get("title"),
        "image_url": COVER_URL.format(id=cover_id, size="M"),
        "image_url_2x": COVER_URL.format(id=cover_id, size="L"),
    }
