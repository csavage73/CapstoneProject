import json
import logging
import re
import hashlib
import hmac
import time
from datetime import datetime, timezone
from decimal import Decimal
from urllib.error import URLError
from urllib.parse import urlencode, urlparse
from urllib.request import Request, urlopen

from django.conf import settings
from django.contrib.auth.decorators import login_required
from django.contrib.auth import get_user_model
from django.db import transaction
from django.core import signing
from django.http import JsonResponse
from django.urls import reverse
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_GET, require_http_methods, require_POST
from django.views.decorators.csrf import csrf_exempt

from .models import Plan, Subscription, StripeCustomer

logger = logging.getLogger(__name__)

# Stripe amounts use minor units; these currencies have no decimal places.
ZERO_DECIMAL_CURRENCIES = {
    'bif', 'clp', 'djf', 'gnf', 'jpy', 'kmf', 'krw', 'mga',
    'pyg', 'rwf', 'vnd', 'vuv', 'xaf', 'xof', 'xpf',
}


def _stripe_request(path, data=None, idempotency_key=None):
    headers = {
        'Authorization': 'Bearer ' + settings.STRIPE_SECRET_KEY,
        'Stripe-Version': '2026-10-28.endive',
    }
    if idempotency_key:
        headers['Idempotency-Key'] = idempotency_key
    body = None
    if data is not None:
        headers['Content-Type'] = 'application/x-www-form-urlencoded'
        body = urlencode(data).encode()
    with urlopen(Request('https://api.stripe.com/v1/' + path, data=body, headers=headers), timeout=10) as response:
        return json.load(response)


def _payment_configuration():
    configurations = _stripe_request('billing_portal/configurations?active=true&limit=100')
    for configuration in configurations['data']:
        if (configuration.get('metadata', {}).get('purpose') == 'studypath_payment_method_v1'
                and configuration['features']['payment_method_update']['enabled']):
            return configuration['id']
    configuration = _stripe_request('billing_portal/configurations', {
        'name': 'StudyPath payment methods',
        'metadata[purpose]': 'studypath_payment_method_v1',
        'features[payment_method_update][enabled]': 'true',
        'features[customer_update][enabled]': 'false',
        'features[invoice_history][enabled]': 'false',
        'features[subscription_cancel][enabled]': 'false',
        'features[subscription_update][enabled]': 'false',
    }, idempotency_key='studypath-payment-method-configuration-v1')
    return configuration['id']


def _ensure_customer(user):
    if not user.stripe_customer_id:
        customer = _stripe_request('customers', {
            'email': user.email, 'name': user.display_name,
            'metadata[studypath_user_id]': str(user.pk),
        }, idempotency_key=f'studypath-customer-{user.pk}-{user.created_at.isoformat()}')
        user.stripe_customer_id = customer['id']
        user.save(update_fields=['stripe_customer_id', 'updated_at'])
    return user.stripe_customer_id


@never_cache
@login_required
@require_http_methods(['GET', 'POST'])
def payment_method(request):
    customer_id = request.user.stripe_customer_id
    if request.method == 'GET' and not customer_id:
        return JsonResponse({'payment_method': None})
    if not settings.STRIPE_SECRET_KEY:
        return JsonResponse({'error': 'Payment methods are temporarily unavailable.'}, status=503)
    try:
        if request.method == 'GET':
            customer = _stripe_request('customers/' + customer_id + '?expand[]=invoice_settings.default_payment_method')
            method = customer.get('invoice_settings', {}).get('default_payment_method')
            summary = None
            if method:
                card = method.get('card')
                summary = ({'type': 'card', 'brand': card['brand'], 'last4': card['last4'],
                            'exp_month': card['exp_month'], 'exp_year': card['exp_year']}
                           if card else {'type': method['type']})
            return JsonResponse({'payment_method': summary})

        configuration_id = _payment_configuration()
        customer_id = _ensure_customer(request.user)

        return_url = request.build_absolute_uri(reverse('studypath:profile'))
        session = _stripe_request('billing_portal/sessions', {
            'customer': customer_id,
            'configuration': configuration_id,
            'return_url': return_url,
            'flow_data[type]': 'payment_method_update',
            'flow_data[after_completion][type]': 'redirect',
            'flow_data[after_completion][redirect][return_url]': return_url,
        })
        parsed = urlparse(session['url'])
        if parsed.scheme != 'https' or parsed.hostname != 'billing.stripe.com':
            raise ValueError('Unexpected portal URL')
        return JsonResponse({'url': session['url']})
    except (URLError, TimeoutError, OSError, ValueError, KeyError, TypeError):
        return JsonResponse({'error': 'Could not access payment methods. Please try again.'}, status=502)


def _invoice_url(value):
    if not value:
        return None
    parsed = urlparse(value)
    return value if parsed.scheme == 'https' and parsed.hostname == 'invoice.stripe.com' else None


def _customer_ids(user):
    return sorted(set(user.stripe_customers.values_list('customer_id', flat=True)) | ({user.stripe_customer_id} if user.stripe_customer_id else set()))


def _upgrade_reference(user):
    message = f'{user.pk}:{user.created_at.isoformat()}:{settings.STRIPE_PRO_PAYMENT_LINK_ID}'
    digest = hmac.new(settings.STRIPE_SECRET_KEY.encode(), message.encode(), hashlib.sha256).hexdigest()
    return f'{user.pk}_{digest}'


def _link_payment_session(session_id, expected_user=None):
    """Reconcile only our completed link sessions with a valid account reference."""
    if not isinstance(session_id, str) or not re.fullmatch(r'cs_[A-Za-z0-9_]{1,240}', session_id):
        raise ValueError('Invalid session ID')
    session = _stripe_request('checkout/sessions/' + session_id + '?expand[]=line_items')
    if (session.get('payment_link') != settings.STRIPE_PRO_PAYMENT_LINK_ID
            or session.get('mode') != 'subscription' or session.get('status') != 'complete'
            or not session.get('subscription')):
        raise ValueError('Not a completed Pro Payment Link session')
    items = session['line_items']['data']
    if (len(items) != 1 or items[0]['price']['id'] != settings.STRIPE_PRO_PAYMENT_LINK_PRICE_ID
            or items[0]['quantity'] != 1):
        raise ValueError('Unexpected price')
    reference = session.get('client_reference_id', '')
    match = re.fullmatch(r'([0-9]+)_[a-f0-9]{64}', reference)
    if not match:
        raise ValueError('Missing account reference')
    user = get_user_model().objects.select_for_update().get(pk=int(match.group(1)))
    if (expected_user is not None and user.pk != expected_user.pk) or not hmac.compare_digest(reference, _upgrade_reference(user)):
        raise ValueError('Invalid account reference')
    customer_id = session.get('customer')
    if not isinstance(customer_id, str) or not re.fullmatch(r'cus_[A-Za-z0-9]+', customer_id):
        raise ValueError('Invalid customer')
    if (get_user_model().objects.filter(stripe_customer_id=customer_id).exclude(pk=user.pk).exists()
            or StripeCustomer.objects.filter(customer_id=customer_id).exclude(user=user).exists()):
        raise ValueError('Customer already belongs to another account')
    if user.stripe_customer_id:
        StripeCustomer.objects.get_or_create(user=user, customer_id=user.stripe_customer_id)
    StripeCustomer.objects.get_or_create(user=user, customer_id=customer_id)
    # Repeated deliveries of an older checkout must not switch the primary customer back.
    if not Subscription.objects.filter(user=user, stripe_subscription_id=session['subscription']).exists():
        user.stripe_customer_id = customer_id
        user.save(update_fields=['stripe_customer_id', 'updated_at'])
    return user


def _sync_pro(user, plan):
    """Read current Stripe state, rather than trusting a browser return or an old event."""
    customer_ids = _customer_ids(user)
    if not customer_ids:
        return None
    matches = []
    for customer_id in customer_ids:
        params = {'customer': customer_id, 'status': 'all', 'limit': 100, 'expand[]': 'data.latest_invoice'}
        while True:
            page = _stripe_request('subscriptions?' + urlencode(params))
            for subscription in page['data']:
                if subscription['customer'] != customer_id:
                    continue
                for item in subscription['items']['data']:
                    if item['price']['id'] in (plan.stripe_price_id, settings.STRIPE_PRO_PAYMENT_LINK_PRICE_ID):
                        matches.append((subscription, item))
                        break
            if not page.get('has_more') or not page['data']:
                break
            params['starting_after'] = page['data'][-1]['id']
    if not matches:
        return None
    priorities = {'active': 4, 'trialing': 4, 'past_due': 3, 'unpaid': 3, 'paused': 3, 'incomplete': 2}
    current, item = max(matches, key=lambda pair: (priorities.get(pair[0]['status'], 0), pair[0]['created']))
    state = current['status']
    invoice = current.get('latest_invoice') or {}
    is_pro = state == 'trialing' or (state == 'active' and isinstance(invoice, dict) and invoice.get('status') == 'paid')
    local_state = {'active': 'active', 'trialing': 'active', 'canceled': 'canceled',
                   'incomplete_expired': 'expired'}.get(state, 'past_due')
    if state == 'active' and not is_pro:
        local_state = 'past_due'
    Subscription.objects.filter(user=user, status='active').exclude(
        stripe_subscription_id=current['id'],
    ).update(status='expired')
    Subscription.objects.update_or_create(stripe_subscription_id=current['id'], defaults={
        'user': user, 'plan': plan, 'status': local_state,
        'current_period_start': datetime.fromtimestamp(item['current_period_start'], timezone.utc),
        'current_period_end': datetime.fromtimestamp(item['current_period_end'], timezone.utc),
        'cancel_at_period_end': current.get('cancel_at_period_end', False),
    })
    return {'id': current['id'], 'status': 'payment_pending' if state == 'active' and not is_pro else state, 'is_pro': is_pro,
            'can_cancel': state in ('active', 'trialing', 'past_due', 'unpaid', 'paused') and not current.get('cancel_at_period_end', False),
            'period_end': datetime.fromtimestamp(item['current_period_end'], timezone.utc).strftime('%b %d, %Y'),
            'cancel_at_period_end': current.get('cancel_at_period_end', False)}


@never_cache
@login_required
@require_POST
def cancel_pro(request):
    if request.POST.get('confirmation') != 'cancel':
        return JsonResponse({'error': 'Please confirm subscription cancellation.'}, status=400)
    if not settings.STRIPE_SECRET_KEY:
        return JsonResponse({'error': 'Subscriptions are temporarily unavailable.'}, status=503)
    try:
        plan = Plan.objects.get(name='StudyPath Pro', is_active=True, stripe_price_id__isnull=False)
        with transaction.atomic():
            user = get_user_model().objects.select_for_update().get(pk=request.user.pk)
            subscription = _sync_pro(user, plan)
            if not subscription or subscription['status'] in ('canceled', 'incomplete_expired'):
                return JsonResponse({'error': 'There is no current Pro subscription to cancel.'}, status=409)
            # Repeated requests for an already scheduled cancellation are harmless.
            if subscription['cancel_at_period_end']:
                return JsonResponse({'subscription': subscription})
            if not subscription['can_cancel']:
                return JsonResponse({'error': 'This subscription cannot be scheduled for cancellation yet.'}, status=409)
            _stripe_request('subscriptions/' + subscription['id'], {'cancel_at_period_end': 'true'})
            subscription = _sync_pro(user, plan)
            if not subscription or not (subscription['cancel_at_period_end'] or subscription['status'] == 'canceled'):
                raise ValueError('Cancellation not confirmed')
            return JsonResponse({'subscription': subscription})
    except Plan.DoesNotExist:
        return JsonResponse({'error': 'The Pro plan has not been configured yet.'}, status=503)
    except (URLError, TimeoutError, OSError, ValueError, KeyError, TypeError):
        return JsonResponse({'error': 'Could not confirm cancellation. Refresh your profile to check its status before trying again.'}, status=502)


@never_cache
@login_required
@require_http_methods(['GET', 'POST'])
def upgrade_pro(request):
    try:
        plan = Plan.objects.get(name='StudyPath Pro', is_active=True, stripe_price_id__isnull=False)
        if not settings.STRIPE_SECRET_KEY:
            return JsonResponse({'error': 'Subscriptions are temporarily unavailable.'}, status=503)
        with transaction.atomic():
            user = get_user_model().objects.select_for_update().get(pk=request.user.pk)
            if request.method == 'GET' and request.GET.get('session_id'):
                user = _link_payment_session(request.GET['session_id'], expected_user=user)
            subscription = _sync_pro(user, plan)
            can_upgrade = not subscription or subscription['status'] in ('canceled', 'incomplete_expired')
            if request.method == 'GET':
                return JsonResponse({'subscription': subscription, 'can_upgrade': can_upgrade,
                                     'price': f'{Decimal(plan.price_cents) / 100:.2f} {plan.currency}/{plan.billing_interval}'})
            if not can_upgrade:
                return JsonResponse({'error': 'You already have a subscription. Update its payment method if payment needs attention.'}, status=409)
            return JsonResponse({'url': settings.STRIPE_PRO_PAYMENT_LINK + '?' + urlencode({
                'client_reference_id': _upgrade_reference(user),
                'prefilled_email': user.email,
            })})
    except Plan.DoesNotExist:
        return JsonResponse({'error': 'The Pro plan has not been configured yet.'}, status=503)
    except (get_user_model().DoesNotExist, URLError, TimeoutError, OSError, ValueError, KeyError, TypeError):
        return JsonResponse({'error': 'Could not access subscriptions. Please try again.'}, status=502)


@csrf_exempt
@require_POST
def stripe_webhook(request):
    secret = settings.STRIPE_WEBHOOK_SECRET
    if not secret:
        logger.warning('Stripe webhook rejected: signing secret is not configured.')
        return JsonResponse({'error': 'Webhook is not configured.'}, status=503)
    reason = 'missing or malformed Stripe-Signature header'
    try:
        parts = [part.split('=', 1) for part in request.headers.get('Stripe-Signature', '').split(',')]
        timestamp = next(value for key, value in parts if key == 't')
        reason = 'invalid signature timestamp'
        age = time.time() - int(timestamp)
        if abs(age) > 300:
            reason = 'signature timestamp outside the five-minute tolerance (clock mismatch or delayed delivery)'
            raise ValueError('Expired signature')
        reason = 'signature mismatch (check the CLI signing secret and restart Django)'
        expected = hmac.new(secret.encode(), timestamp.encode() + b'.' + request.body, hashlib.sha256).hexdigest()
        if not any(hmac.compare_digest(expected, value) for key, value in parts if key == 'v1'):
            raise ValueError('Invalid signature')
        reason = 'invalid JSON event body'
        event = json.loads(request.body)
        if not isinstance(event, dict):
            raise ValueError('Expected an event object')
    except (ValueError, StopIteration, TypeError):
        # Log only our fixed diagnostic text, never the signature, secret or event body.
        logger.warning('Stripe webhook rejected: %s.', reason)
        return JsonResponse({'error': 'Invalid webhook.'}, status=400)
    supported = {'checkout.session.completed', 'checkout.session.async_payment_succeeded', 'customer.subscription.created',
                 'customer.subscription.updated', 'customer.subscription.deleted',
                 'invoice.paid', 'invoice.payment_failed'}
    if event.get('type') not in supported:
        return JsonResponse({'received': True})
    try:
        customer_id = event['data']['object']['customer']
        if not isinstance(customer_id, str) or not customer_id.startswith('cus_'):
            return JsonResponse({'error': 'Invalid customer.'}, status=400)
        with transaction.atomic():
            obj = event['data']['object']
            if (event['type'].startswith('checkout.session.')
                    and obj.get('payment_link') == settings.STRIPE_PRO_PAYMENT_LINK_ID):
                if not obj.get('client_reference_id'):
                    return JsonResponse({'received': True})
                user = _link_payment_session(obj['id'])
            else:
                user = get_user_model().objects.select_for_update().filter(stripe_customer_id=customer_id).first()
                if not user:
                    mapping = StripeCustomer.objects.filter(customer_id=customer_id).first()
                    if mapping:
                        user = get_user_model().objects.select_for_update().get(pk=mapping.user_id)
            if user:
                plan = Plan.objects.get(name='StudyPath Pro', is_active=True, stripe_price_id__isnull=False)
                _sync_pro(user, plan)
        return JsonResponse({'received': True})
    except (get_user_model().DoesNotExist, Plan.DoesNotExist, URLError, TimeoutError, OSError, ValueError, KeyError, TypeError):
        return JsonResponse({'error': 'Subscription update could not be processed.'}, status=502)


@never_cache
@login_required
@require_GET
def billing_history(request):
    customer_ids = _customer_ids(request.user)
    if not customer_ids:
        return JsonResponse({'invoices': [], 'next_cursor': None})
    positions = {}
    cursor = request.GET.get('starting_after', '')
    if cursor:
        try:
            state = signing.loads(cursor, salt='billing-history', max_age=86400)
            positions = state['positions']
            if state['user'] != request.user.pk or not isinstance(positions, dict):
                raise ValueError('Invalid cursor')
            if any(customer not in customer_ids or not isinstance(value, str)
                   or not re.fullmatch(r'in_[A-Za-z0-9]{1,250}', value) for customer, value in positions.items()):
                raise ValueError('Invalid cursor')
        except (signing.BadSignature, ValueError, KeyError, TypeError):
            return JsonResponse({'error': 'Invalid billing history page.'}, status=400)
    if not settings.STRIPE_SECRET_KEY:
        return JsonResponse({'error': 'Billing history is temporarily unavailable.'}, status=503)
    try:
        combined = []
        has_more = False
        for customer_id in customer_ids:
            params = {'customer': customer_id, 'limit': 21}
            if customer_id in positions:
                params['starting_after'] = positions[customer_id]
            result = _stripe_request('invoices?' + urlencode(params))
            has_more = has_more or result['has_more']
            combined.extend(invoice for invoice in result['data'] if invoice['customer'] == customer_id)
        # Stable sorting preserves Stripe's order for invoices created in the same second.
        combined.sort(key=lambda invoice: invoice['created'], reverse=True)
        has_more = has_more or len(combined) > 20
        invoices = []
        for invoice in combined[:20]:
            positions[invoice['customer']] = invoice['id']
            if invoice['status'] == 'draft':
                continue
            currency = invoice['currency'].lower()
            amount = Decimal(invoice['total'])
            total = str(amount) if currency in ZERO_DECIMAL_CURRENCIES else f'{amount / 100:.2f}'
            invoices.append({
                'number': invoice.get('number') or invoice['id'],
                'date': datetime.fromtimestamp(invoice['created'], timezone.utc).strftime('%b %d, %Y'),
                'total': total + ' ' + currency.upper(),
                'status': invoice['status'],
                'url': _invoice_url(invoice.get('hosted_invoice_url')),
            })
        next_cursor = signing.dumps({'user': request.user.pk, 'positions': positions}, salt='billing-history') if has_more else None
        return JsonResponse({'invoices': invoices, 'next_cursor': next_cursor})
    except (URLError, TimeoutError, OSError, ValueError, KeyError, TypeError):
        return JsonResponse({'error': 'Could not load billing history. Please try again.'}, status=502)
