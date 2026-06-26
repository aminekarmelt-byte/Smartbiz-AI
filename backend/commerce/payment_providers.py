from __future__ import annotations

from typing import Any

import requests
from django.conf import settings


class PaymentProviderError(RuntimeError):
    pass


PAPI_PROVIDER_MAP = {
    'MVOLA': 'MVOLA',
    'ORANGE_MONEY': 'ORANGE_MONEY',
    # The current Papi API documents this exact value.
    'AIRTEL_MONEY': 'ARTEL_MONEY',
    'PAPI_LINK': None,
}


def normalize_mg_phone(value: str) -> str:
    digits = ''.join(char for char in str(value or '') if char.isdigit())
    if digits.startswith('0') and len(digits) == 10:
        return '+261' + digits[1:]
    if digits.startswith('261'):
        return '+' + digits
    return '+' + digits if digits else ''


def create_mobile_payment(*, order, provider: str | None, phone: str, amount, reference: str) -> dict[str, Any]:
    mode = str(getattr(settings, 'PAYMENT_PROVIDER', 'demo')).lower()
    if int(amount) < 300:
        raise PaymentProviderError('Le montant Papi doit être au moins de 300 Ar.')
    if mode == 'demo':
        return {
            'mode': 'demo',
            'paymentLink': '',
            'notificationToken': f'DEMO-{reference}',
            'paymentReference': reference,
        }
    if mode != 'papi':
        raise PaymentProviderError(f'Fournisseur de paiement inconnu : {mode}')
    if not settings.PAYMENT_API_KEY:
        raise PaymentProviderError('PAYMENT_API_KEY non configurée.')
    if provider and provider not in PAPI_PROVIDER_MAP:
        raise PaymentProviderError('Opérateur Mobile Money non pris en charge.')
    papi_provider = PAPI_PROVIDER_MAP.get(provider) if provider else None
    client_name = order.customer.display_name if order.customer else 'Client SmartBiz'
    payload: dict[str, Any] = {
        'amount': int(amount),
        'clientName': client_name,
        'reference': reference,
        'description': f'Paiement SmartBiz {order.number}',
        'successUrl': f'{settings.PUBLIC_APP_URL}/payment/success',
        'failureUrl': f'{settings.PUBLIC_APP_URL}/payment/failure',
        'notificationUrl': f'{settings.PUBLIC_APP_URL}/api/commerce/payment-webhooks/papi/',
        'validDuration': 30,
        'payerPhone': normalize_mg_phone(phone),
        'payerEmail': order.customer.email if order.customer and order.customer.email else '',
        'testReason': 'SmartBiz integration test',
        'isTestMode': bool(settings.PAYMENT_TEST_MODE),
    }
    if papi_provider:
        payload['provider'] = papi_provider
    try:
        response = requests.post(
            settings.PAYMENT_API_URL,
            headers={'Content-Type': 'application/json', 'Token': settings.PAYMENT_API_KEY},
            json=payload,
            timeout=30,
        )
        data = response.json()
    except (requests.RequestException, ValueError) as exc:
        raise PaymentProviderError('Le service de paiement ne répond pas correctement.') from exc
    if not response.ok:
        error = data.get('error') if isinstance(data, dict) else data
        if isinstance(error, dict):
            error = error.get('message') or error.get('code') or error
        raise PaymentProviderError(str(error or data))
    result = data.get('data') or {}
    if not result.get('notificationToken'):
        raise PaymentProviderError('Le fournisseur n’a pas retourné de jeton de notification.')
    return {'mode': 'papi', **result}
