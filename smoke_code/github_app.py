"""
Native GitHub App authentication for Smoke Code.
Mints RS256 JWTs and installation access tokens so all PR comments,
inline reviews, suggestions, and Check Runs are authored by `smoke-code[bot]`
instead of `github-actions[bot]`.
"""

import base64
import json
import os
import time
from pathlib import Path
from typing import Optional

import requests
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding


def _b64url(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def _load_private_key(raw_key: str):
    key_str = raw_key.strip()
    # Allow passing a path to a .pem file or literal PEM with escaped \n
    if not key_str.startswith("-----BEGIN") and Path(key_str).is_file():
        key_str = Path(key_str).read_text(encoding="utf-8")
    else:
        key_str = key_str.replace("\\n", "\n")
    return serialization.load_pem_private_key(key_str.encode("utf-8"), password=None)


def create_app_jwt(app_id: str, private_key_pem: str, ttl_seconds: int = 540) -> str:
    """Generate a signed RS256 JWT for authenticating as a GitHub App."""
    now = int(time.time())
    header = _b64url(json.dumps({"alg": "RS256", "typ": "JWT"}, separators=(",", ":")).encode("utf-8"))
    payload = _b64url(
        json.dumps(
            {"iat": now - 60, "exp": now + ttl_seconds, "iss": str(app_id)},
            separators=(",", ":"),
        ).encode("utf-8")
    )
    signing_input = f"{header}.{payload}".encode("ascii")
    private_key = _load_private_key(private_key_pem)
    signature = private_key.sign(signing_input, padding.PKCS1v15(), hashes.SHA256())
    return f"{header}.{payload}.{_b64url(signature)}"


def get_installation_token(
    app_id: Optional[str] = None,
    private_key_pem: Optional[str] = None,
    installation_id: Optional[int] = None,
    repo: Optional[str] = None,
    api_url: str = "https://api.github.com",
) -> str:
    """
    Mint a GitHub App installation access token for `smoke-code[bot]`.
    Resolves installation_id automatically from `repo` if not provided.
    """
    aid = app_id or os.getenv("SMOKECODE_APP_ID")
    pkey = private_key_pem or os.getenv("SMOKECODE_APP_PRIVATE_KEY")
    if not aid or not pkey:
        raise ValueError("SMOKECODE_APP_ID and SMOKECODE_APP_PRIVATE_KEY are required.")

    jwt_token = create_app_jwt(aid, pkey)
    headers = {
        "Authorization": f"Bearer {jwt_token}",
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28",
    }
    base = api_url.rstrip("/")

    inst_id = installation_id
    if not inst_id:
        if not repo:
            raise ValueError("Either installation_id or repo (owner/name) is required.")
        r = requests.get(f"{base}/repos/{repo}/installation", headers=headers, timeout=20)
        r.raise_for_status()
        inst_id = int(r.json()["id"])

    resp = requests.post(
        f"{base}/app/installations/{inst_id}/access_tokens",
        headers=headers,
        timeout=20,
    )
    resp.raise_for_status()
    return resp.json()["token"]
