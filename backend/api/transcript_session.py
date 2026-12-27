"""Identify the submitting client for private customer transcript read-backs."""

import hashlib
import hmac
import re
import secrets

from fastapi import HTTPException, Request, Response


_COOKIE = "dellivery_transcript"


def transcript_owner(request: Request, response: Response | None = None) -> str | None:
    token = request.cookies.get(_COOKIE, "")
    if not re.fullmatch(r"[0-9a-f]{64}", token):
        if response is None:
            return None
        token = secrets.token_hex(32)
        response.set_cookie(_COOKIE, token, path="/api", httponly=True, samesite="strict",
                            secure=request.url.scheme == "https")
    return hashlib.sha256(token.encode()).hexdigest()



def has_operator_access(request: Request) -> bool:
    key = request.app.state.settings.ops_access_key.get_secret_value()
    supplied = request.headers.get("Authorization", "")
    return bool(key) and hmac.compare_digest(supplied.encode(), f"Bearer {key}".encode())


def require_operator(request: Request) -> None:
    if not has_operator_access(request):
        raise HTTPException(403, "Operator access required")


def customer_chat_token(key: str, conversation_id: int) -> str:
    return hmac.digest(key.encode(), f"customer-chat:{conversation_id}".encode(), "sha256").hex()


def valid_customer_chat_token(request: Request, response: Response, key: str | None, conversation_id: int) -> bool:
    cookie = "dellivery_chat_access"
    supplied = request.headers.get("X-Customer-Chat-Token")
    token = supplied or request.cookies.get(cookie, "")
    if not key or not re.fullmatch(r"[0-9a-f]{64}", token):
        return False
    if not hmac.compare_digest(token, customer_chat_token(key, conversation_id)):
        return False
    if supplied and request.cookies.get(cookie) != token:
        response.set_cookie(cookie, token, path=f"/api/chat/conversations/{conversation_id}",
                            httponly=True, samesite="strict", secure=request.url.scheme == "https")
    return True
