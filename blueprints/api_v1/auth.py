import hmac
import logging

from flask import current_app, request

from .errors import ApiError

logger = logging.getLogger(__name__)


def check_bearer_token():
    """`Authorization: Bearer <API_TOKEN>` を確認する。失敗したら ApiError(401) を投げる。"""
    expected = current_app.config.get('API_TOKEN')
    if not expected:
        logger.warning("API_TOKEN is not configured; rejecting /api/v1 request.")
        raise ApiError(401, 'unauthorized', 'サーバーに API_TOKEN が設定されていません。')

    header = request.headers.get('Authorization', '')
    scheme, _, token = header.partition(' ')
    if scheme.lower() != 'bearer' or not token:
        raise ApiError(401, 'unauthorized', 'Bearer トークンが必要です。')
    if not hmac.compare_digest(token.strip().encode(), expected.encode()):
        raise ApiError(401, 'unauthorized', 'トークンが正しくありません。')
