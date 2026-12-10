#!/usr/bin/env python3
"""
Fetch every page of the NVD Source API 2.0 and write a JSON file mapping
each source identifier (an email address or UUID) to the source's "name".

Usage:
    python3 nvd_sources.py                      # writes nvd_sources.json
    python3 nvd_sources.py -o out.json
    python3 nvd_sources.py --retries 8
    NVD_API_KEY=xxxx python3 nvd_sources.py     # faster rate limit

Only the Python standard library is required.
"""

import argparse
import http.client
import json
import os
import random
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

BASE_URL = "https://services.nvd.nist.gov/rest/json/source/2.0"
PAGE_SIZE = 1000  # maximum allowed by the API

DEFAULT_RETRIES = 6
BACKOFF_BASE = 2.0    # seconds; doubles each attempt (2, 4, 8, 16, ...)
BACKOFF_MAX = 120.0   # cap for a single wait
# NVD signals rate limiting with 403 (sometimes 429); 5xx are transient.
RETRY_STATUS = {403, 429, 500, 502, 503, 504}


def log(msg):
    print(msg, file=sys.stderr, flush=True)


def backoff_delay(attempt, retry_after=None):
    """Exponential backoff with jitter; honours a Retry-After header."""
    if retry_after is not None:
        try:
            return min(BACKOFF_MAX, float(retry_after)) + random.uniform(0, 1)
        except ValueError:
            pass  # Retry-After may be an HTTP date; fall back to backoff
    delay = min(BACKOFF_MAX, BACKOFF_BASE * (2 ** (attempt - 1)))
    return delay + random.uniform(0, delay * 0.25)


def fetch_page(start_index, api_key=None, retries=DEFAULT_RETRIES):
    """Fetch one page, retrying transient failures with exponential backoff."""
    params = urllib.parse.urlencode(
        {"startIndex": start_index, "resultsPerPage": PAGE_SIZE}
    )
    req = urllib.request.Request(f"{BASE_URL}?{params}")
    req.add_header("User-Agent", "nvd-source-mapper/1.0")
    if api_key:
        req.add_header("apiKey", api_key)

    attempt = 0
    while True:
        attempt += 1
        retry_after = None
        try:
            with urllib.request.urlopen(req, timeout=60) as resp:
                return json.load(resp)
        except urllib.error.HTTPError as e:  # must precede URLError
            if e.code not in RETRY_STATUS:
                raise  # e.g. 400/404: retrying will not help
            reason = f"HTTP {e.code}"
            retry_after = e.headers.get("Retry-After") if e.headers else None
        except (urllib.error.URLError, OSError, http.client.HTTPException) as e:
            # DNS failure, timeout, connection reset, truncated response...
            reason = f"{type(e).__name__}: {e}"
        except json.JSONDecodeError as e:
            # Gateway returned an HTML error page or a partial body
            reason = f"invalid JSON ({e})"

        if attempt > retries:
            raise RuntimeError(
                f"startIndex={start_index}: giving up after {attempt} attempts "
                f"(last error: {reason})"
            )
        wait = backoff_delay(attempt, retry_after)
        log(f"  {reason}; retry {attempt}/{retries} in {wait:.1f}s")
        time.sleep(wait)


def build_mapping(api_key=None, retries=DEFAULT_RETRIES):
    mapping = {}
    start_index = 0
    # Public limit: 5 requests / 30s without a key, 50 / 30s with one.
    delay = 0.7 if api_key else 6.5

    while True:
        log(f"Fetching startIndex={start_index} ...")
        data = fetch_page(start_index, api_key, retries)

        sources = data.get("sources", [])
        total = data.get("totalResults", 0)

        for source in sources:
            name = source.get("name")
            for identifier in source.get("sourceIdentifiers", []):
                mapping[identifier] = name

        start_index += len(sources)
        log(f"  {start_index}/{total} sources processed")

        if not sources or start_index >= total:
            break
        time.sleep(delay)

    return mapping


def main():
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("-o", "--output", default="nvd_sources.json",
                        help="output file (default: nvd_sources.json)")
    parser.add_argument("--api-key", default=os.environ.get("NVD_API_KEY"),
                        help="NVD API key (default: $NVD_API_KEY)")
    parser.add_argument("--retries", type=int, default=DEFAULT_RETRIES,
                        help=f"max retries per page (default: {DEFAULT_RETRIES})")
    args = parser.parse_args()

    mapping = build_mapping(args.api_key, args.retries)

    with open(args.output, "w", encoding="utf-8") as f:
        json.dump(mapping, f, indent=2, ensure_ascii=False, sort_keys=True)

    log(f"Wrote {len(mapping)} identifiers to {args.output}")


if __name__ == "__main__":
    main()