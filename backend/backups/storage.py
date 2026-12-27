"""Saves a file in S3-compatible storage (Cloudflare R2).

Signed with AWS Signature Version 4, which R2 uses. Written out here because saving one file is all
that is needed, and the official library is large.
"""

import hashlib
import hmac
from collections.abc import Mapping
from datetime import UTC, datetime
from pathlib import Path
from urllib.parse import quote, urlsplit

import httpx


def signature(
    *,
    method: str,
    path: str,
    headers: Mapping[str, str],
    payload_hash: str,
    access_key: str,
    secret_key: str,
    region: str,
) -> str:
    """The Authorization header. `headers` has lower-case names, `host` and `x-amz-date`."""
    names = ";".join(sorted(headers))
    canonical = "\n".join(
        [
            method,
            quote(path, safe="/-_.~"),
            "",  # no query
            *(f"{name}:{headers[name].strip()}" for name in sorted(headers)),
            "",
            names,
            payload_hash,
        ]
    )
    when = headers["x-amz-date"]
    scope = f"{when[:8]}/{region}/s3/aws4_request"
    digest = hashlib.sha256(canonical.encode()).hexdigest()
    key = f"AWS4{secret_key}".encode()
    for part in (when[:8], region, "s3", "aws4_request"):
        key = hmac.digest(key, part.encode(), hashlib.sha256)
    to_sign = f"AWS4-HMAC-SHA256\n{when}\n{scope}\n{digest}"
    signed = hmac.digest(key, to_sign.encode(), hashlib.sha256).hex()
    return (
        f"AWS4-HMAC-SHA256 Credential={access_key}/{scope},SignedHeaders={names},Signature={signed}"
    )


class Storage:
    def __init__(
        self,
        client: httpx.Client,
        *,
        endpoint: str,
        bucket: str,
        access_key: str,
        secret_key: str,
    ) -> None:
        self._client = client
        self._endpoint = endpoint.rstrip("/")
        self._bucket = bucket
        self._access_key = access_key
        self._secret_key = secret_key

    def _headers(self, method: str, path: str, payload_hash: str) -> dict[str, str]:
        headers = {
            "host": urlsplit(self._endpoint).netloc,
            "x-amz-content-sha256": payload_hash,
            "x-amz-date": datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ"),
        }
        headers["authorization"] = signature(
            method=method,
            path=path,
            headers=headers,
            payload_hash=payload_hash,
            access_key=self._access_key,
            secret_key=self._secret_key,
            region="auto",
        )
        return headers

    def save(self, file: Path, name: str) -> None:
        """Sends the file, then asks for its size. The storage itself checks the contents: it
        refuses a file that doesn't match the hash in the signature."""
        with file.open("rb") as contents:
            payload_hash = hashlib.file_digest(contents, "sha256").hexdigest()
        path = f"/{self._bucket}/{name}"
        size = file.stat().st_size
        with file.open("rb") as contents:
            sent = self._client.put(
                self._endpoint + path,
                content=iter(lambda: contents.read(1 << 20), b""),
                headers=self._headers("PUT", path, payload_hash) | {"content-length": str(size)},
            )
        if sent.status_code != 200:
            raise SystemExit(f"The storage refused {name}: HTTP {sent.status_code}")
        nothing = hashlib.sha256(b"").hexdigest()
        kept = self._client.head(
            self._endpoint + path, headers=self._headers("HEAD", path, nothing)
        )
        if kept.status_code != 200 or kept.headers.get("content-length") != str(size):
            raise SystemExit(f"{name} is not in the storage as it was sent.")
