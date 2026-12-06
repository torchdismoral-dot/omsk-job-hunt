from __future__ import annotations

import asyncio
import hmac
import os
from dataclasses import dataclass

import aiohttp

PLATEGA_BASE_URL = "https://app.platega.io"
PLATEGA_TIMEOUT_SECONDS = 10
PREMIUM_PRICE_RUB = 100
PREMIUM_FULL_PRICE_RUB = 199
PREMIUM_DAYS = 30
PREMIUM_DESCRIPTION = f"OmWork Premium на {PREMIUM_DAYS} дней"
CONFIRMED_STATUS = "CONFIRMED"


class PlategaError(Exception):
    """Platega недоступна или ответила не в ожидаемом формате."""


@dataclass(frozen=True)
class PlategaCredentials:
    merchant_id: str
    secret: str

    def headers(self) -> dict[str, str]:
        return {"X-MerchantId": self.merchant_id, "X-Secret": self.secret}


def credentials() -> PlategaCredentials | None:
    merchant_id = (os.environ.get("PLATEGA_MERCHANT_ID") or "").strip()
    secret = (os.environ.get("PLATEGA_SECRET") or "").strip()
    if not merchant_id or not secret:
        return None
    return PlategaCredentials(merchant_id, secret)


def callback_authorized(creds: PlategaCredentials, headers) -> bool:
    return hmac.compare_digest(headers.get("X-MerchantId", ""), creds.merchant_id) and hmac.compare_digest(
        headers.get("X-Secret", ""), creds.secret
    )


async def _request(method: str, path: str, creds: PlategaCredentials, **kwargs) -> dict:
    timeout = aiohttp.ClientTimeout(total=PLATEGA_TIMEOUT_SECONDS)
    try:
        async with aiohttp.ClientSession(timeout=timeout) as session:
            async with session.request(
                method, f"{PLATEGA_BASE_URL}{path}", headers=creds.headers(), **kwargs
            ) as response:
                response.raise_for_status()
                data = await response.json()
    except (aiohttp.ClientError, asyncio.TimeoutError, ValueError) as error:
        raise PlategaError(type(error).__name__) from error
    if not isinstance(data, dict):
        raise PlategaError("ответ не объект")
    return data


async def create_transaction(creds: PlategaCredentials, return_url: str) -> tuple[str, str]:
    """(transactionId, адрес платёжной страницы)."""
    payload = {
        "paymentDetails": {"amount": PREMIUM_PRICE_RUB, "currency": "RUB"},
        "description": PREMIUM_DESCRIPTION,
        "return": return_url,
        "failedUrl": return_url,
    }
    data = await _request("POST", "/v2/transaction/process", creds, json=payload)
    transaction_id, url = data.get("transactionId"), data.get("url")
    if not isinstance(transaction_id, str) or not isinstance(url, str):
        raise PlategaError("в ответе нет transactionId или url")
    return transaction_id, url


async def transaction_status(creds: PlategaCredentials, transaction_id: str) -> str:
    data = await _request("GET", f"/transaction/{transaction_id}", creds)
    status = data.get("status")
    if not isinstance(status, str):
        raise PlategaError("в ответе нет status")
    return status
