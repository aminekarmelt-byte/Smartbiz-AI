from __future__ import annotations

import re
import unicodedata
import uuid
from decimal import Decimal

import requests
from django.conf import settings
from django.db import transaction
from django.utils import timezone

from accounts.models import User
from commerce.models import Order, OrderItem, PaymentPushRequest, Product
from commerce.payment_providers import PaymentProviderError, create_mobile_payment
from commerce.services import prepare_order_for_payment
from operations.models import Notification

from .models import Message


MG_STRONG = {
    'salama', 'azafady', 'misaotra', 'ohatrinona', 'vidiny', 'entana', 'hividy', 'mividy',
    'hamandrika', 'raisiko', 'ampidinina', 'mahaliana', 'tadiaviko', 'ilaiko', 'mila',
    'afaka', 'alefa', 'aterina', 'fandoavana', 'vola', 'commande', 'baiko', 'manana',
    'misy', 'mbola', 'lany', 'mety', 'tsara', 'lafo', 'mora', 'ianao', 'izaho', 'aho',
    'aminareo', 'anareo', 'ataovy', 'tena', 'mba', 've', 'eny', 'tsia', 'iza', 'aiza',
    'oviana', 'firy', 'ahoana', 'izany', 'izao', 'ilay', 'ity', 'io', 'ko', 'anao',
    'volako', 'ariary', 'ariany', 'za', 'izaho', 'ividy', 'hividy', 'mety', 'met', 'am',
    'anaty', 'aminny', 'tianao', 'tiako', 'raha', 'ka', 'dia', 'mba', 'zany', 'zao',
}
MG_PHRASES = (
    'mbola misy', 'misy ve', 'ohatrinona ny', 'tiako hovidiana', 'te hividy', 'mila an',
    'ataovy commande', 'manaiky aho', 'mety amiko', 'azafady mba', 'afaka alefa',
    'fomba fandoavana', 'aterina any', 'misaotra betsaka', 'mety ve', 'met ve',
    'volako dia', 'za ividy', 'te hividy aho', 'ariary ve',
)
FR_STRONG = {
    'bonjour', 'bonsoir', 'merci', 'prix', 'combien', 'disponible', 'acheter', 'commande',
    'livraison', 'paiement', 'souhaite', 'voudrais', 'besoin', 'produit', 'garantie',
    'adresse', 'confirme', 'accepte', 'prends', 'cher', 'réduction', 'budget', 'envoyer',
    'avez', 'pouvez', 'vous', 'nous', 'mon', 'ma', 'mes', 'quel', 'quelle', 'comment',
    'je', 'veux', 'veut', 'deux', 'trois', 'pour', 'avec', 'sans', 'dans', 'sur', 'un', 'une',
}
FR_PHRASES = (
    'je voudrais', 'je souhaite', 'je confirme', 'est-ce que', 'quel est', 'combien coûte',
    'encore disponible', 'mode de paiement', 'livraison à', 'merci beaucoup',
    "j'en veux", 'je veux', "j'ai", 'je peux', 'je vais',
)
CONFIRM_FR = (
    'je confirme', "j'accepte", 'je prends', 'commandez', 'validez', 'ok pour moi',
    'ça me va', 'c’est bon', "c'est bon", 'je valide', 'd accord je prends',
)
CONFIRM_MG = (
    'manaiky aho', 'raisiko', 'ataovy commande', 'hamandrika', 'eny raisiko',
    'mety amiko', 'ataovy ary', 'ekeko', 'tiako io', 'alefaso',
)
NEGOTIATE_WORDS = (
    'remise', 'réduction', 'moins cher', 'dernier prix', 'négocier', 'budget', 'lafo',
    'ampidinina', 'mora kokoa', 'vidiny farany', 'volako', 'budget-ko', 'mety ve', 'met ve',
)
PRICE_WORDS = ('prix', 'combien', 'tarif', 'ohatrinona', 'vidiny', 'coûte', 'coute')
STOCK_WORDS = ('stock', 'disponible', 'encore', 'mbola misy', 'misy ve', 'tahiry', 'lany ve')
BUY_WORDS = ('je veux', 'je voudrais', 'je souhaite', 'hividy', 'te hividy', 'ividy', 'za ividy', 'ilaiko', 'tadiaviko', 'raisiko')


def _normalize(value: str) -> str:
    value = unicodedata.normalize('NFKD', value or '')
    value = ''.join(char for char in value if not unicodedata.combining(char))
    value = value.replace('’', "'")
    return re.sub(r'\s+', ' ', value.lower()).strip()


def detect_language(text: str, fallback: str = 'fr') -> str:
    """Deterministic FR/MG detection tuned for short commerce messages.

    Short neutral replies such as "ok" keep the conversation language instead of
    switching the whole thread back to French.
    """
    normalized = _normalize(text)
    if not normalized:
        return fallback if fallback in {'fr', 'mg'} else 'fr'
    tokens = set(re.findall(r"[a-z']+", normalized))
    mg = sum(2 for word in tokens if word in MG_STRONG)
    fr = sum(2 for word in tokens if word in FR_STRONG)
    mg += sum(4 for phrase in MG_PHRASES if _normalize(phrase) in normalized)
    fr += sum(4 for phrase in FR_PHRASES if _normalize(phrase) in normalized)
    if normalized in {'salama', 'misaotra', 'azafady', 'eny', 'tsia'}:
        return 'mg'
    if normalized in {'bonjour', 'bonsoir', 'merci', 'salut'}:
        return 'fr'
    if mg == fr or max(mg, fr) < 2:
        return fallback if fallback in {'fr', 'mg'} else 'fr'
    return 'mg' if mg > fr else 'fr'


def detect_intent(text: str) -> str:
    lower = _normalize(text)
    if any(_normalize(word) in lower for word in CONFIRM_FR + CONFIRM_MG):
        return 'CONFIRM_ORDER'
    if any(_normalize(word) in lower for word in NEGOTIATE_WORDS):
        return 'NEGOTIATION'
    if any(_normalize(word) in lower for word in PRICE_WORDS):
        return 'PRICE'
    if any(_normalize(word) in lower for word in STOCK_WORDS):
        return 'STOCK'
    if any(_normalize(word) in lower for word in BUY_WORDS):
        return 'BUY'
    if any(word in lower for word in ('bonjour', 'bonsoir', 'salama', 'hello', 'salut')):
        return 'GREETING'
    return 'GENERAL'


def _format_ariary(value) -> str:
    return f"{int(value):,}".replace(',', ' ') + ' Ar'


def find_product(text: str, company):
    normalized = _normalize(text)
    products = list(Product.objects.filter(company=company, is_active=True))
    best = None
    best_score = 0
    for product in products:
        score = 0
        for index, term in enumerate([product.name, product.sku, product.brand, product.category]):
            normalized_term = _normalize(term)
            if not normalized_term:
                continue
            if normalized_term in normalized:
                score += 18 if index < 2 else 6
            for token in normalized_term.split():
                if len(token) >= 3 and re.search(rf'\b{re.escape(token)}\b', normalized):
                    score += 3
        if score > best_score:
            best, best_score = product, score
    return best if best_score >= 3 else None


def extract_quantity(text: str) -> Decimal:
    normalized = _normalize(text)
    named = {'iray': 1, 'roa': 2, 'telo': 3, 'quatre': 4, 'deux': 2, 'trois': 3, 'un': 1, 'une': 1}
    for word, number in named.items():
        if re.search(rf'\b{word}\b', normalized):
            return Decimal(number)
    match = re.search(r'\b(\d{1,3})\b', normalized)
    if not match:
        return Decimal('1')
    return Decimal(max(1, min(99, int(match.group(1)))))


def _context_text(conversation, current_text: str) -> str:
    previous = list(conversation.messages.order_by('-created_at').values_list('body', flat=True)[:10])
    return ' '.join(reversed(previous)) + ' ' + current_text


def _negotiation_reply(product, language: str) -> str:
    if not product:
        return (
            'Azoko tsara fa zava-dehibe ny budget. Lazao azafady ny vokatra, ny fampiasana azy ary ny vola kasainao; hitady ny safidy tena mahasoa aho.'
            if language == 'mg'
            else 'Je comprends, le budget est important. Donnez-moi le produit, l’usage prévu et votre budget maximum ; je chercherai le meilleur compromis.'
        )
    if language == 'mg':
        return (
            f'Ny {product.name} dia {_format_ariary(product.sale_price)}, misy garantie {product.warranty_months} volana '
            f'ary {int(product.stock)} no tahiry. Ho an’ny asa inona izy ary firy ny budget farany? Afaka mampitaha modèle hafa aho.'
        )
    return (
        f'Le {product.name} est à {_format_ariary(product.sale_price)}, avec {product.warranty_months} mois de garantie '
        f'et {int(product.stock)} unité(s) en stock. Quel usage prévoyez-vous et quel est votre budget maximum ? Je peux comparer une alternative.'
    )


def _llm_reply(*, text: str, language: str, intent: str, product, company, conversation=None):
    provider = str(getattr(settings, 'AI_PROVIDER', 'rules')).lower()
    api_key = getattr(settings, 'AI_API_KEY', '')
    base_url = getattr(settings, 'AI_BASE_URL', '')
    model = getattr(settings, 'AI_MODEL', '')
    if provider not in {'openai_compatible', 'llm'} or not (api_key and base_url and model):
        return None
    history = []
    if conversation:
        history = list(conversation.messages.order_by('-created_at').values('direction', 'body')[:12])
        history.reverse()
    product_context = 'Aucun produit identifié.'
    if product:
        product_context = (
            f'Produit: {product.name}; prix: {_format_ariary(product.sale_price)}; stock: {int(product.stock)}; '
            f'garantie: {product.warranty_months} mois; catégorie: {product.category or "non renseignée"}.'
        )
    system_prompt = f"""Tu es le vendeur conversationnel de {company.name}. Réponds uniquement en {'malgache naturel' if language == 'mg' else 'français naturel'}.
Tu conseilles comme un vendeur humain sérieux, chaleureux et concis. Tu poses une seule question utile à la fois.
N'invente jamais prix, stock, remise, paiement ou livraison. Ne demande jamais de PIN, code secret ou mot de passe.
Tu peux expliquer, qualifier le besoin et aider à choisir. La création de commande et le paiement sont contrôlés par l'application.
Intention: {intent}. {product_context}"""
    messages = [{'role': 'system', 'content': system_prompt}]
    for row in history:
        messages.append({'role': 'user' if row['direction'] == 'IN' else 'assistant', 'content': row['body'][:1800]})
    messages.append({'role': 'user', 'content': text[:2000]})
    try:
        response = requests.post(
            base_url.rstrip('/') + '/chat/completions',
            headers={'Authorization': f'Bearer {api_key}', 'Content-Type': 'application/json'},
            json={'model': model, 'messages': messages, 'temperature': 0.35, 'max_tokens': 320},
            timeout=getattr(settings, 'AI_TIMEOUT_SECONDS', 20),
        )
        response.raise_for_status()
        content = response.json()['choices'][0]['message']['content'].strip()
        return content[:3000] if content else None
    except (requests.RequestException, KeyError, IndexError, TypeError, ValueError):
        return None


def build_reply(text: str, company, conversation=None):
    fallback = conversation.language if conversation and conversation.language in {'fr', 'mg'} else 'fr'
    language = detect_language(text, fallback=fallback)
    intent = detect_intent(text)
    context = _context_text(conversation, text) if conversation else text
    product = find_product(context, company)

    if intent == 'NEGOTIATION':
        reply = _negotiation_reply(product, language)
    elif intent == 'PRICE':
        if product:
            reply = (
                f'Ny vidin’ny {product.name} dia {_format_ariary(product.sale_price)}. Misy {int(product.stock)} ary {product.warranty_months} volana ny garantie. Firy no ilainao?'
                if language == 'mg'
                else f'Le {product.name} coûte {_format_ariary(product.sale_price)}. Il reste {int(product.stock)} unité(s), avec {product.warranty_months} mois de garantie. Quelle quantité vous faut-il ?'
            )
        else:
            reply = 'Lazao azafady ny modèle tadiavinao.' if language == 'mg' else 'Quel modèle souhaitez-vous exactement ?'
    elif intent == 'STOCK':
        if product:
            available = product.product_type == 'SERVICE' or product.stock > 0
            if language == 'mg':
                reply = (
                    f'Eny, mbola misy {int(product.stock)} ny {product.name}, amin’ny vidiny {_format_ariary(product.sale_price)}. Te-hamandrika firy ianao?'
                    if available else f'Miala tsiny, lany tahiry ny {product.name}. Te hahita modèle mitovitovy ve ianao?'
                )
            else:
                reply = (
                    f'Oui, {int(product.stock)} unité(s) de {product.name} sont disponibles à {_format_ariary(product.sale_price)}. Quelle quantité souhaitez-vous réserver ?'
                    if available else f'Le {product.name} est momentanément épuisé. Souhaitez-vous une alternative proche ?'
                )
        else:
            reply = 'Lazao ny modèle na référence hanamarinako ny tahiry.' if language == 'mg' else 'Indiquez le modèle ou la référence à vérifier.'
    elif intent == 'BUY':
        if product:
            reply = (
                f'Tsara. Ny {product.name} dia {_format_ariary(product.sale_price)} ary {int(product.stock)} no misy. Firy no tianao ary azonao hamafisina ve ny commande?'
                if language == 'mg'
                else f'Très bien. Le {product.name} est à {_format_ariary(product.sale_price)} et {int(product.stock)} unité(s) sont disponibles. Quelle quantité voulez-vous, puis confirmez-vous la commande ?'
            )
        else:
            reply = 'Inona marina ny vokatra tianao hovidiana?' if language == 'mg' else 'Quel produit souhaitez-vous acheter exactement ?'
    elif intent == 'GREETING':
        reply = (
            f'Salama, tongasoa eto amin’ny {company.name}. Inona no vokatra na fitaovana tadiavinao?'
            if language == 'mg' else f'Bonjour et bienvenue chez {company.name}. Quel produit ou équipement recherchez-vous ?'
        )
    else:
        reply = (
            'Azoko. Lazao azafady ny vokatra, ny habetsahana ary ny budget-nao; hanamarina ny vidiny sy ny tahiry aho.'
            if language == 'mg' else 'J’ai compris. Précisez le produit, la quantité et votre budget ; je vérifierai le prix et le stock.'
        )
    return {'language': language, 'intent': intent, 'reply': reply, 'product': product, 'provider': 'smartbiz-rules'}


def suggest_reply(text, company_name='SmartBiz'):
    language = detect_language(text)
    intent = detect_intent(text)
    if intent == 'NEGOTIATION':
        reply = _negotiation_reply(None, language)
    elif language == 'mg':
        reply = 'Salama, misaotra nifandray taminay. Inona no vokatra sy habetsahana ilainao?'
    else:
        reply = 'Bonjour, merci de nous avoir contactés. Quel produit et quelle quantité recherchez-vous ?'
    return {'language': language, 'intent': intent, 'reply': reply, 'provider': 'smartbiz-rules'}


def _next_order_number(company) -> str:
    sequence = Order.objects.filter(company=company).count() + 1
    number = f'CMD-{company.id:02d}-{sequence:06d}'
    while Order.objects.filter(company=company, number=number).exists():
        sequence += 1
        number = f'CMD-{company.id:02d}-{sequence:06d}'
    return number


@transaction.atomic
def create_ai_order(conversation, product, quantity, summary: str):
    if hasattr(conversation, 'generated_order'):
        return conversation.generated_order, False
    agent = conversation.assigned_to or User.objects.filter(company=conversation.company, role='AGENT', is_active=True).first()
    if not agent:
        return None, False
    quantity = min(quantity, product.stock) if product.product_type == 'PRODUCT' else quantity
    if quantity <= 0:
        return None, False
    order = Order.objects.create(
        company=conversation.company,
        number=_next_order_number(conversation.company),
        customer=conversation.customer,
        agent=agent,
        source_conversation=conversation,
        status=Order.Status.DRAFT,
        channel=conversation.channel,
        delivery_mode='À CONFIRMER',
        notes='Commande préparée automatiquement après confirmation explicite du client.',
        ai_generated=True,
        ai_confirmed=True,
        ai_summary=summary,
    )
    OrderItem.objects.create(order=order, product=product, description=product.name, quantity=quantity, unit_price=product.sale_price)
    order.recalculate()
    Notification.objects.create(
        company=conversation.company,
        recipient=agent,
        kind=Notification.Kind.AI_ORDER,
        title='Commande confirmée par le client',
        message=f'L’assistant a préparé {order.number}.',
        target_path=f'/orders?order={order.id}',
        target_id=order.id,
    )
    return order, True


def _maybe_create_payment_link(order) -> str:
    if not getattr(settings, 'AI_AUTO_PREPARE_PAYMENT', True):
        return ''
    if str(getattr(settings, 'PAYMENT_PROVIDER', 'demo')).lower() != 'papi' or not settings.PAYMENT_API_KEY:
        return ''
    order = prepare_order_for_payment(order=order, actor=order.agent, notify_cashiers=True)
    pending = order.push_requests.filter(status=PaymentPushRequest.Status.PENDING).first()
    if pending and pending.payment_link:
        return pending.payment_link
    reference = f'CHAT-{uuid.uuid4().hex[:12].upper()}'
    result = create_mobile_payment(
        order=order,
        provider='PAPI_LINK',
        phone=order.customer.phone if order.customer else '',
        amount=order.balance,
        reference=reference,
    )
    push = PaymentPushRequest.objects.create(
        company=order.company,
        order=order,
        provider='PAPI_LINK',
        phone=order.customer.phone if order.customer else '',
        amount=order.balance,
        external_reference=reference,
        notification_token=result.get('notificationToken', ''),
        payment_link=result.get('paymentLink', ''),
        requested_by=order.agent,
        provider_payload=result,
    )
    order.status = Order.Status.PUSH_PENDING
    order.save(update_fields=['status', 'updated_at'])
    return push.payment_link


@transaction.atomic
def process_incoming_message(conversation, incoming_message):
    analysis = build_reply(incoming_message.body, conversation.company, conversation)
    language, intent, product, reply = analysis['language'], analysis['intent'], analysis['product'], analysis['reply']
    order = None
    payment_link = ''
    if intent != 'CONFIRM_ORDER':
        enhanced = _llm_reply(
            text=incoming_message.body, language=language, intent=intent, product=product,
            company=conversation.company, conversation=conversation,
        )
        if enhanced:
            reply = enhanced
            analysis['provider'] = 'openai-compatible'

    incoming_message.language = language
    incoming_message.intent = intent
    incoming_message.is_read = False
    incoming_message.metadata = {**incoming_message.metadata, 'product_id': product.id if product else None, 'automation': 'smartbiz-ai'}
    incoming_message.save(update_fields=['language', 'intent', 'is_read', 'metadata', 'updated_at'])
    conversation.language = language
    conversation.last_intent = intent
    conversation.last_message_at = timezone.now()
    conversation.last_inbound_at = timezone.now()
    conversation.automation_error = ''
    conversation.save(update_fields=['language', 'last_intent', 'last_message_at', 'last_inbound_at', 'automation_error', 'updated_at'])

    if intent == 'CONFIRM_ORDER':
        context = _context_text(conversation, incoming_message.body)
        product = product or find_product(context, conversation.company)
        if product and (product.product_type == 'SERVICE' or product.stock > 0):
            quantity = extract_quantity(incoming_message.body)
            order, created = create_ai_order(conversation, product, quantity, f'Client: {quantity} × {product.name} via {conversation.channel}.')
            if order:
                try:
                    payment_link = _maybe_create_payment_link(order)
                except PaymentProviderError as exc:
                    conversation.automation_error = str(exc)
                    conversation.save(update_fields=['automation_error', 'updated_at'])
                if language == 'mg':
                    reply = f'Voaray ny fanamafisanao. Efa nomaniko ny commande {order.number} mitentina {_format_ariary(order.total)}.'
                    reply += f' Azonao atao eto ny mandoa: {payment_link}' if payment_link else ' Hamarinin’ny mpiasanay izao ny fandoavana sy ny livraison.'
                else:
                    reply = f'Votre confirmation est enregistrée. La commande {order.number}, d’un montant de {_format_ariary(order.total)}, est prête.'
                    reply += f' Vous pouvez payer avec ce lien sécurisé : {payment_link}' if payment_link else ' Notre équipe va maintenant confirmer le paiement et la livraison.'
                if not created:
                    reply = (
                        f'Efa voasoratra ny commande {order.number}; eo am-panamarinana azy ny mpiasanay.'
                        if language == 'mg' else f'La commande {order.number} est déjà enregistrée et en cours de traitement.'
                    )
        else:
            reply = (
                'Voaray ny fanamafisanao, fa mila ny modèle marina aloha aho vao mamorona commande.'
                if language == 'mg' else 'Votre confirmation est notée, mais il me faut le modèle exact avant de créer la commande.'
            )

    outgoing = Message.objects.create(
        company=conversation.company,
        conversation=conversation,
        direction='OUT',
        sender_name='SmartBiz AI',
        body=reply,
        language=language,
        intent=intent,
        status='QUEUED',
        is_ai_generated=True,
        is_read=True,
        metadata={
            'provider': analysis['provider'], 'order_id': order.id if order else None,
            'payment_link': payment_link, 'automatic': True, 'incoming_message_id': incoming_message.id,
        },
    )
    conversation.last_message_at = outgoing.created_at
    conversation.last_outbound_at = outgoing.created_at
    conversation.save(update_fields=['last_message_at', 'last_outbound_at', 'updated_at'])

    if not order and conversation.assigned_to:
        Notification.objects.create(
            company=conversation.company, recipient=conversation.assigned_to,
            kind=Notification.Kind.MESSAGE, title=f'Nouveau message {conversation.get_channel_display()}',
            message=incoming_message.body[:180], target_path=f'/inbox?conversation={conversation.id}', target_id=conversation.id,
        )
    return {'analysis': analysis, 'reply_message': outgoing, 'order': order}
