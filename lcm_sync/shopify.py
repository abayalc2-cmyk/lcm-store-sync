"""Talking to a Shopify store's Admin API with the store's own app (client ID and secret)."""
import json
import os
import time

import requests

API_VERSION = os.environ.get("SHOPIFY_API_VERSION", "2026-10")


class Shop:
    def __init__(self, domain, client_id, client_secret, label, session=None):
        if not (domain and client_id and client_secret):
            raise SystemExit(f"Missing the {label} store's address, client ID or client secret (see README: GitHub secrets)")
        self.domain = domain.strip().lower().replace("https://", "").strip("/")
        self.label = label
        self.http = session or requests.Session()
        self.url = f"https://{self.domain}/admin/api/{API_VERSION}/graphql.json"
        r = self.http.post(f"https://{self.domain}/admin/oauth/access_token", timeout=60,
                           data={"grant_type": "client_credentials", "client_id": client_id, "client_secret": client_secret})
        if r.status_code != 200 or "access_token" not in r.text:
            raise SystemExit(f"The {label} store refused the app's client ID and secret ({r.status_code}). "
                             "Check the secrets, and that the app is installed on that store.")
        self.token = r.json()["access_token"]

    def gql(self, query, variables=None):
        for attempt in range(7):
            try:
                r = self.http.post(self.url, json={"query": query, "variables": variables or {}},
                                   headers={"X-Shopify-Access-Token": self.token}, timeout=120)
            except (requests.ConnectionError, requests.Timeout):
                if attempt == 6:
                    raise
                time.sleep(5 + attempt * 10)
                continue
            if r.status_code in (429, 500, 502, 503, 504):
                time.sleep(2 + attempt * 4)
                continue
            if r.status_code in (401, 403):
                raise RuntimeError(f"{self.label} store: access denied ({r.status_code}). The app may be missing a permission: {r.text[:300]}")
            r.raise_for_status()
            data = r.json()
            errors = data.get("errors")
            if errors and any((e.get("extensions") or {}).get("code") == "THROTTLED" for e in errors):
                time.sleep(2 + attempt * 4)
                continue
            if errors:
                text = json.dumps(errors)[:600]
                if "ACCESS_DENIED" in text:
                    raise RuntimeError(f"{self.label} store: the app is missing a permission for this: {text}")
                raise RuntimeError(f"{self.label} store: {text}")
            return data["data"]
        raise RuntimeError(f"{self.label} store kept refusing or throttling the connection")


def paged(shop, query, path, variables=None, size=100):
    """Every node of a connection. path: where the connection sits in the result, e.g. "blog.articles"."""
    after = None
    while True:
        data = shop.gql(query, {**(variables or {}), "first": size, "after": after})
        conn = data
        for key in path.split("."):
            conn = (conn or {}).get(key)
        if not conn:
            return
        yield from conn["nodes"]
        if not conn["pageInfo"]["hasNextPage"]:
            return
        after = conn["pageInfo"]["endCursor"]


def check(result, name):
    errors = (result or {}).get("userErrors") or (result or {}).get("mediaUserErrors") or []
    if errors:
        raise RuntimeError(f"{name}: " + "; ".join(f"{e.get('field')}: {e.get('message')}" for e in errors))
    return result


def connect():
    """Both stores from the environment (GitHub secrets, or a local .env file)."""
    try:
        from dotenv import load_dotenv
        load_dotenv()
    except ImportError:
        pass
    env = os.environ.get
    main = Shop(env("MAIN_SHOPIFY_STORE"), env("MAIN_SHOPIFY_CLIENT_ID"), env("MAIN_SHOPIFY_CLIENT_SECRET"), "International")
    pak = Shop(env("PAK_SHOPIFY_STORE"), env("PAK_SHOPIFY_CLIENT_ID"), env("PAK_SHOPIFY_CLIENT_SECRET"), "LCM Pak")
    if main.domain == pak.domain:
        raise SystemExit("MAIN_SHOPIFY_STORE and PAK_SHOPIFY_STORE are the same store: check the secrets")
    return main, pak
