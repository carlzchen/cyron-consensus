"""MinIO object storage for report PDFs (bucket names honour CC_MINIO_BUCKET_PREFIX for test isolation)."""

from __future__ import annotations

import hashlib
import io
from datetime import timedelta
from functools import lru_cache

from minio import Minio

from consensus.core.config import get_settings


def bucket(name: str) -> str:
    return f"{get_settings().minio_bucket_prefix}{name}"


REPORTS = "consensus-reports"


def reports_bucket() -> str:
    return bucket(REPORTS)


@lru_cache(maxsize=4)
def _client(endpoint: str, key: str, secret: str, secure: bool) -> Minio:
    return Minio(endpoint, access_key=key, secret_key=secret, secure=secure)


def get_client() -> Minio:
    s = get_settings()
    return _client(s.minio_endpoint, s.minio_access_key, s.minio_secret_key, s.minio_secure)


def ensure_buckets() -> None:
    c = get_client()
    if not c.bucket_exists(reports_bucket()):
        c.make_bucket(reports_bucket())


def put_pdf(key: str, data: bytes) -> str:
    """Store a PDF under key in the reports bucket; returns its sha256 hex digest."""
    get_client().put_object(
        reports_bucket(), key, io.BytesIO(data), len(data), content_type="application/pdf"
    )
    return hashlib.sha256(data).hexdigest()


def get_object(key: str) -> bytes:
    resp = get_client().get_object(reports_bucket(), key)
    try:
        return resp.read()
    finally:
        resp.close()
        resp.release_conn()


def exists(key: str) -> bool:
    try:
        get_client().stat_object(reports_bucket(), key)
        return True
    except Exception:
        return False


@lru_cache(maxsize=4)
def _public_client(endpoint: str, key: str, secret: str, secure: bool) -> Minio:
    # region given explicitly so presigning never needs a network round trip to the browser-facing endpoint
    return Minio(endpoint, access_key=key, secret_key=secret, secure=secure, region="us-east-1")


def presigned_url(key: str, minutes: int = 15) -> str:
    """URL the BROWSER can open: signed for CC_MINIO_PUBLIC_ENDPOINT (e.g. 127.0.0.1:9000), not the in-cluster host."""
    s = get_settings()
    c = _public_client(
        s.minio_public_endpoint or s.minio_endpoint, s.minio_access_key, s.minio_secret_key, s.minio_secure
    )
    return c.presigned_get_object(reports_bucket(), key, expires=timedelta(minutes=minutes))


def report_key(stock_code: str, report_id: str) -> str:
    return f"reports/{stock_code}/{report_id}.pdf"
