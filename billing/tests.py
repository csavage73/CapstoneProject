import io
import json
import hashlib
import hmac
import time
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.parse import parse_qs, urlparse

from django.contrib.auth import get_user_model
from django.test import Client, TestCase, override_settings
from django.urls import reverse
from django.conf import settings
from django.core import signing
from .models import Plan, Subscription, StripeCustomer
from .views import _upgrade_reference


@override_settings(STRIPE_SECRET_KEY='sk_test_fake_for_tests_only')
class BillingHistoryTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.user = get_user_model().objects.create_user(email='billing@example.com', stripe_customer_id='cus_current')

    def setUp(self):
        self.client.force_login(self.user)
        self.invoice = {
            'id': 'in_first', 'customer': 'cus_current', 'number': 'INV-001',
            'created': 1793318400, 'total': 1299, 'currency': 'usd', 'status': 'paid',
            'hosted_invoice_url': 'https://invoice.stripe.com/i/example',
        }

    def provider_response(self, invoices=None, has_more=False):
        return io.BytesIO(json.dumps({
            'data': [self.invoice] if invoices is None else invoices, 'has_more': has_more,
        }).encode())

    @patch('billing.views.urlopen')
    def test_history_is_scoped_to_signed_in_customer_and_not_cached(self, stripe):
        stripe.return_value = self.provider_response()
        response = self.client.get(reverse('billing_history'), {'customer': 'cus_someone_else'})
        self.assertEqual(response.status_code, 200)
        invoice = response.json()['invoices'][0]
        self.assertEqual(invoice['total'], '12.99 USD')
        self.assertEqual(invoice['status'], 'paid')
        self.assertEqual(invoice['url'], self.invoice['hosted_invoice_url'])
        self.assertEqual(invoice['number'], 'INV-001')
        query = parse_qs(urlparse(stripe.call_args.args[0].full_url).query)
        self.assertEqual(query['customer'], ['cus_current'])
        self.assertIn('no-store', response.headers['Cache-Control'])
        self.assertNotContains(response, 'sk_test_fake_for_tests_only')

    @patch('billing.views.urlopen')
    def test_unlinked_account_has_empty_history_without_stripe_request(self, stripe):
        self.user.stripe_customer_id = None
        self.user.save(update_fields=['stripe_customer_id'])
        response = self.client.get(reverse('billing_history'))
        self.assertEqual(response.json(), {'invoices': [], 'next_cursor': None})
        stripe.assert_not_called()

    @patch('billing.views.urlopen')
    def test_authentication_and_get_required(self, stripe):
        self.assertEqual(self.client.post(reverse('billing_history')).status_code, 405)
        self.client.logout()
        self.assertEqual(self.client.get(reverse('billing_history')).status_code, 302)
        stripe.assert_not_called()

    @patch('billing.views.urlopen')
    def test_pagination_keeps_customer_filter(self, stripe):
        stripe.return_value = self.provider_response(has_more=True)
        cursor = signing.dumps({'user': self.user.pk, 'positions': {'cus_current': 'in_previous'}}, salt='billing-history')
        response = self.client.get(reverse('billing_history'), {'starting_after': cursor})
        self.assertEqual(signing.loads(response.json()['next_cursor'], salt='billing-history')['positions'], {'cus_current': 'in_first'})
        query = parse_qs(urlparse(stripe.call_args.args[0].full_url).query)
        self.assertEqual(query['starting_after'], ['in_previous'])
        self.assertEqual(query['customer'], ['cus_current'])

    @patch('billing.views.urlopen')
    def test_invalid_cursor_is_rejected(self, stripe):
        response = self.client.get(reverse('billing_history'), {'starting_after': 'invalid&customer=other'})
        self.assertEqual(response.status_code, 400)
        stripe.assert_not_called()

    @patch('billing.views.urlopen')
    def test_filters_other_users_and_drafts_and_handles_zero_decimal_currency(self, stripe):
        stripe.return_value = self.provider_response([
            {**self.invoice, 'customer': 'cus_other'},
            {**self.invoice, 'status': 'draft'},
            {**self.invoice, 'currency': 'jpy', 'total': 1200, 'hosted_invoice_url': None},
        ])
        invoices = self.client.get(reverse('billing_history')).json()['invoices']
        self.assertEqual(len(invoices), 1)
        self.assertEqual(invoices[0]['total'], '1200 JPY')
        self.assertIsNone(invoices[0]['url'])

    @patch('billing.views.urlopen')
    def test_provider_errors_do_not_expose_details(self, stripe):
        stripe.side_effect = HTTPError('https://api.stripe.com', 401, 'private provider detail', {}, None)
        response = self.client.get(reverse('billing_history'))
        self.assertEqual(response.status_code, 502)
        self.assertNotContains(response, 'private provider detail', status_code=502)
        self.assertNotContains(response, 'sk_test_fake_for_tests_only', status_code=502)

    @override_settings(STRIPE_SECRET_KEY='')
    @patch('billing.views.urlopen')
    def test_missing_configuration_is_not_reported_as_empty_history(self, stripe):
        self.assertEqual(self.client.get(reverse('billing_history')).status_code, 503)
        stripe.assert_not_called()

    @patch('billing.views.urlopen')
    def test_unsafe_invoice_links_are_not_exposed(self, stripe):
        stripe.return_value = self.provider_response([{**self.invoice, 'hosted_invoice_url': 'javascript:alert(1)'}])
        self.assertIsNone(self.client.get(reverse('billing_history')).json()['invoices'][0]['url'])

    @patch('billing.views.urlopen')
    def test_history_retains_invoices_from_earlier_customers(self, stripe):
        StripeCustomer.objects.create(user=self.user, customer_id='cus_old')
        stripe.side_effect = [self.provider_response(), self.provider_response([
            {**self.invoice, 'id': 'in_old', 'number': 'OLD-001', 'customer': 'cus_old', 'created': 1},
        ])]
        response = self.client.get(reverse('billing_history'))
        self.assertEqual([item['number'] for item in response.json()['invoices']], ['INV-001', 'OLD-001'])

    @patch('billing.views.urlopen')
    def test_same_second_invoices_preserve_provider_pagination_order(self, stripe):
        invoices = [{**self.invoice, 'id': f'in_{number:02}', 'number': str(number)} for number in range(21)]
        stripe.return_value = self.provider_response(invoices)
        response = self.client.get(reverse('billing_history'))
        self.assertEqual([item['number'] for item in response.json()['invoices']], [str(number) for number in range(20)])
        cursor = signing.loads(response.json()['next_cursor'], salt='billing-history')
        self.assertEqual(cursor['positions']['cus_current'], 'in_19')


@override_settings(STRIPE_SECRET_KEY='sk_test_fake_for_tests_only')
class PaymentMethodTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.user = get_user_model().objects.create_user(email='payment@example.com')

    def setUp(self):
        self.client.force_login(self.user)
        self.configuration = {'id': 'bpc_methods', 'metadata': {'purpose': 'studypath_payment_method_v1'},
                              'features': {'payment_method_update': {'enabled': True}}}
        self.portal_url = 'https://billing.stripe.com/p/session/test_example'

    def link_customer(self):
        self.user.stripe_customer_id = 'cus_current'
        self.user.save(update_fields=['stripe_customer_id'])

    @patch('billing.views._stripe_request')
    def test_unlinked_account_has_no_method_and_get_creates_nothing(self, stripe):
        self.assertEqual(self.client.get(reverse('payment_method')).json(), {'payment_method': None})
        stripe.assert_not_called()

    @patch('billing.views._stripe_request')
    def test_add_links_new_customer_and_opens_only_payment_flow(self, stripe):
        stripe.side_effect = [{'data': [self.configuration]}, {'id': 'cus_created'}, {'url': self.portal_url}]
        response = self.client.post(reverse('payment_method'), {'customer': 'cus_someone_else', 'return_url': 'https://evil.example'})
        self.assertEqual(response.json(), {'url': self.portal_url})
        self.user.refresh_from_db()
        self.assertEqual(self.user.stripe_customer_id, 'cus_created')
        create = stripe.call_args_list[1]
        self.assertEqual(create.args[0], 'customers')
        self.assertEqual(create.args[1]['email'], self.user.email)
        self.assertIn('idempotency_key', create.kwargs)
        session = stripe.call_args_list[2].args[1]
        self.assertEqual(session['customer'], 'cus_created')
        self.assertEqual(session['flow_data[type]'], 'payment_method_update')
        self.assertEqual(session['return_url'], 'http://testserver/studypath/profile/')
        self.assertIn('no-store', response.headers['Cache-Control'])

    @patch('billing.views._stripe_request')
    def test_update_reuses_existing_customer(self, stripe):
        self.link_customer()
        stripe.side_effect = [{'data': [self.configuration]}, {'url': self.portal_url}]
        self.assertEqual(self.client.post(reverse('payment_method')).status_code, 200)
        self.assertEqual(stripe.call_count, 2)
        self.assertEqual(stripe.call_args.args[1]['customer'], 'cus_current')

    @patch('billing.views._stripe_request')
    def test_summary_exposes_only_masked_card_details(self, stripe):
        self.link_customer()
        stripe.return_value = {'invoice_settings': {'default_payment_method': {
            'id': 'pm_private', 'billing_details': {'email': 'private@example.com'},
            'card': {'brand': 'visa', 'last4': '4242', 'exp_month': 12, 'exp_year': 2030, 'fingerprint': 'private'},
        }}}
        response = self.client.get(reverse('payment_method'), {'customer': 'cus_other'})
        self.assertEqual(response.json()['payment_method'], {
            'type': 'card', 'brand': 'visa', 'last4': '4242', 'exp_month': 12, 'exp_year': 2030,
        })
        self.assertIn('customers/cus_current?', stripe.call_args.args[0])
        self.assertNotContains(response, 'private')

    @patch('billing.views._stripe_request')
    def test_payment_configuration_disables_other_actions(self, stripe):
        self.link_customer()
        stripe.side_effect = [{'data': []}, {'id': 'bpc_new'}, {'url': self.portal_url}]
        self.assertEqual(self.client.post(reverse('payment_method')).status_code, 200)
        options = stripe.call_args_list[1].args[1]
        self.assertEqual(options['features[payment_method_update][enabled]'], 'true')
        self.assertEqual(options['features[subscription_cancel][enabled]'], 'false')
        self.assertEqual(options['features[subscription_update][enabled]'], 'false')

    @patch('billing.views._stripe_request')
    def test_login_and_csrf_are_required(self, stripe):
        client = Client(enforce_csrf_checks=True)
        client.force_login(self.user)
        self.assertEqual(client.post(reverse('payment_method')).status_code, 403)
        self.assertEqual(client.put(reverse('payment_method')).status_code, 403)
        self.client.logout()
        self.assertEqual(self.client.post(reverse('payment_method')).status_code, 302)
        stripe.assert_not_called()

    @patch('billing.views._stripe_request')
    def test_provider_failure_allows_retry_without_recreating_customer(self, stripe):
        stripe.side_effect = [{'data': [self.configuration]}, {'id': 'cus_created'}, TimeoutError()]
        self.assertEqual(self.client.post(reverse('payment_method')).status_code, 502)
        self.user.refresh_from_db()
        self.assertEqual(self.user.stripe_customer_id, 'cus_created')
        stripe.side_effect = [{'data': [self.configuration]}, {'url': self.portal_url}]
        self.assertEqual(self.client.post(reverse('payment_method')).status_code, 200)

    @override_settings(STRIPE_SECRET_KEY='')
    @patch('billing.views._stripe_request')
    def test_missing_key_is_reported_without_contacting_stripe(self, stripe):
        self.assertEqual(self.client.post(reverse('payment_method')).status_code, 503)
        stripe.assert_not_called()

    @patch('billing.views._stripe_request')
    def test_unexpected_redirect_is_rejected(self, stripe):
        self.link_customer()
        stripe.side_effect = [{'data': [self.configuration]}, {'url': 'https://evil.example'}]
        self.assertEqual(self.client.post(reverse('payment_method')).status_code, 502)


@override_settings(STRIPE_SECRET_KEY='sk_test_fake', STRIPE_WEBHOOK_SECRET='whsec_fake')
class UpgradeProTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.user = get_user_model().objects.create_user(email='pro@example.com', stripe_customer_id='cus_pro')
        cls.plan = Plan.objects.create(name='StudyPath Pro', price_cents=999, stripe_price_id='price_pro')

    def setUp(self):
        self.client.force_login(self.user)
        self.checkout = {'id': 'cs_first', 'url': 'https://checkout.stripe.com/c/pay/test_example',
                         'status': 'open', 'mode': 'subscription', 'metadata': {'pro_price': 'price_pro'}}
        self.subscription = {
            'id': 'sub_pro', 'customer': 'cus_pro', 'status': 'active', 'created': 1793318400,
            'latest_invoice': {'status': 'paid'},
            'cancel_at_period_end': False, 'items': {'data': [{
                'price': {'id': 'price_pro'}, 'current_period_start': 1793318400,
                'current_period_end': 1795996800,
            }]},
        }

    def event(self, event_type='customer.subscription.updated', timestamp=None):
        body = json.dumps({'type': event_type, 'data': {'object': {'customer': 'cus_pro'}}}).encode()
        timestamp = str(int(time.time()) if timestamp is None else timestamp)
        signature = hmac.new(b'whsec_fake', timestamp.encode() + b'.' + body, hashlib.sha256).hexdigest()
        return body, f't={timestamp},v1={signature}'

    @patch('billing.views._stripe_request')
    def test_upgrade_uses_supplied_link_and_signed_account_reference(self, stripe):
        stripe.return_value = {'data': []}
        response = self.client.post(reverse('upgrade_pro'), {'price': 'price_cheap', 'customer': 'cus_other'})
        link = response.json()['url']
        self.assertTrue(link.startswith(settings.STRIPE_PRO_PAYMENT_LINK + '?'))
        self.assertEqual(parse_qs(urlparse(link).query)['client_reference_id'], [_upgrade_reference(self.user)])
        self.assertEqual(stripe.call_count, 1)
        self.assertFalse(Subscription.objects.exists())

    @patch('billing.views._stripe_request')
    def test_repeated_clicks_reuse_the_same_account_reference(self, stripe):
        stripe.return_value = {'data': []}
        first = self.client.post(reverse('upgrade_pro')).json()['url']
        self.assertEqual(self.client.post(reverse('upgrade_pro')).json()['url'], first)
        self.assertEqual(stripe.call_count, 2)

    @patch('billing.views._stripe_request')
    def test_active_subscription_blocks_second_upgrade(self, stripe):
        stripe.return_value = {'data': [self.subscription]}
        self.assertEqual(self.client.post(reverse('upgrade_pro')).status_code, 409)
        self.assertEqual(stripe.call_count, 1)
        self.assertEqual(Subscription.objects.get().status, 'active')

    @patch('billing.views._stripe_request')
    def test_unpaid_or_incomplete_subscription_does_not_get_pro_or_duplicate(self, stripe):
        for state in ['past_due', 'unpaid', 'incomplete']:
            with self.subTest(state=state):
                stripe.return_value = {'data': [{**self.subscription, 'status': state}]}
                response = self.client.get(reverse('upgrade_pro'))
                self.assertFalse(response.json()['subscription']['is_pro'])
                self.assertFalse(response.json()['can_upgrade'])
                self.assertEqual(self.client.post(reverse('upgrade_pro')).status_code, 409)

    @patch('billing.views._stripe_request')
    def test_return_url_flag_does_not_grant_pro(self, stripe):
        stripe.return_value = {'data': []}
        response = self.client.get(reverse('upgrade_pro'), {'checkout': 'success'})
        self.assertIsNone(response.json()['subscription'])
        self.assertFalse(Subscription.objects.exists())

    @patch('billing.views._stripe_request')
    def test_processing_payment_does_not_grant_pro(self, stripe):
        stripe.return_value = {'data': [{**self.subscription, 'latest_invoice': {'status': 'open'}}]}
        response = self.client.get(reverse('upgrade_pro'))
        self.assertFalse(response.json()['subscription']['is_pro'])
        self.assertFalse(response.json()['can_upgrade'])
        self.assertEqual(Subscription.objects.get().status, 'past_due')

    @patch('billing.views._stripe_request')
    def test_unsigned_session_cannot_link_an_account(self, stripe):
        stripe.return_value = {'payment_link': settings.STRIPE_PRO_PAYMENT_LINK_ID, 'mode': 'subscription', 'status': 'complete',
                               'subscription': 'sub_new', 'client_reference_id': str(self.user.pk),
                               'line_items': {'data': [{'price': {'id': settings.STRIPE_PRO_PAYMENT_LINK_PRICE_ID}, 'quantity': 1}]}}
        self.assertEqual(self.client.get(reverse('upgrade_pro'), {'session_id': 'cs_test_bad'}).status_code, 502)
        self.user.refresh_from_db()
        self.assertEqual(self.user.stripe_customer_id, 'cus_pro')

    @patch('billing.views._stripe_request')
    def test_canceled_subscription_can_upgrade_again(self, stripe):
        stripe.return_value = {'data': [{**self.subscription, 'status': 'canceled'}]}
        self.assertEqual(self.client.post(reverse('upgrade_pro')).status_code, 200)
        self.assertEqual(Subscription.objects.get().status, 'canceled')

    @patch('billing.views._stripe_request')
    def test_only_own_pro_price_qualifies(self, stripe):
        stripe.return_value = {'data': [{**self.subscription, 'customer': 'cus_other'}, {
            **self.subscription, 'items': {'data': [{'price': {'id': 'price_other'}}]},
        }]}
        self.assertIsNone(self.client.get(reverse('upgrade_pro')).json()['subscription'])
        self.assertFalse(Subscription.objects.exists())

    @patch('billing.views._stripe_request')
    def test_signed_webhook_updates_once_and_refetches_current_state(self, stripe):
        stripe.return_value = {'data': [self.subscription]}
        body, signature = self.event()
        client = Client(enforce_csrf_checks=True)
        for _ in range(2):
            response = client.post(reverse('stripe_webhook'), body, content_type='application/json', HTTP_STRIPE_SIGNATURE=signature)
            self.assertEqual(response.status_code, 200)
        self.assertEqual(Subscription.objects.count(), 1)
        self.assertEqual(Subscription.objects.get().status, 'active')
        stripe.return_value = {'data': [{**self.subscription, 'status': 'canceled'}]}
        client.post(reverse('stripe_webhook'), body, content_type='application/json', HTTP_STRIPE_SIGNATURE=signature)
        self.assertEqual(Subscription.objects.get().status, 'canceled')

    @patch('billing.views._stripe_request')
    def test_invalid_and_expired_webhook_signatures_are_rejected(self, stripe):
        body, valid = self.event()
        _, expired = self.event(timestamp=int(time.time()) - 600)
        for signature, reason in [('', 'malformed Stripe-Signature'), ('invalid', 'malformed Stripe-Signature'),
                                  (valid + 'wrong', 'signature mismatch'), (expired, 'five-minute tolerance')]:
            with self.assertLogs('billing.views', level='WARNING') as logs:
                response = self.client.post(reverse('stripe_webhook'), body, content_type='application/json', HTTP_STRIPE_SIGNATURE=signature)
            self.assertEqual(response.status_code, 400)
            logged = ' '.join(logs.output)
            self.assertIn(reason, logged)
            self.assertNotIn('whsec_fake', logged)
            self.assertNotIn(body.decode(), logged)
            if 'v1=' in signature:
                self.assertNotIn(signature, logged)
        stripe.assert_not_called()

    @patch('billing.views._stripe_request')
    def test_webhook_failure_requests_retry_and_does_not_grant_pro(self, stripe):
        stripe.side_effect = TimeoutError()
        body, signature = self.event()
        self.assertEqual(self.client.post(reverse('stripe_webhook'), body, content_type='application/json', HTTP_STRIPE_SIGNATURE=signature).status_code, 502)
        self.assertFalse(Subscription.objects.exists())

    @patch('billing.views._stripe_request')
    def test_upgrade_requires_authentication_and_csrf(self, stripe):
        client = Client(enforce_csrf_checks=True)
        client.force_login(self.user)
        self.assertEqual(client.post(reverse('upgrade_pro')).status_code, 403)
        self.client.logout()
        self.assertEqual(self.client.post(reverse('upgrade_pro')).status_code, 302)
        stripe.assert_not_called()

    def payment_link_session(self):
        return {
            'id': 'cs_test_link', 'payment_link': settings.STRIPE_PRO_PAYMENT_LINK_ID,
            'mode': 'subscription', 'status': 'complete', 'subscription': 'sub_link', 'customer': 'cus_new',
            'client_reference_id': _upgrade_reference(self.user),
            'line_items': {'data': [{'price': {'id': settings.STRIPE_PRO_PAYMENT_LINK_PRICE_ID}, 'quantity': 1}]},
        }

    def link_provider_response(self, path, *args, **kwargs):
        if path.startswith('checkout/sessions/'):
            return self.payment_link_session()
        if 'customer=cus_new' in path:
            return {'data': [{**self.subscription, 'id': 'sub_link', 'customer': 'cus_new',
                             'items': {'data': [{**self.subscription['items']['data'][0],
                                                'price': {'id': settings.STRIPE_PRO_PAYMENT_LINK_PRICE_ID}}]}}]}
        return {'data': []}

    @patch('billing.views._stripe_request')
    def test_payment_link_return_binds_customer_and_preserves_old_mapping(self, stripe):
        stripe.side_effect = self.link_provider_response
        response = self.client.get(reverse('upgrade_pro'), {'session_id': 'cs_test_link'})
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.json()['subscription']['is_pro'])
        self.user.refresh_from_db()
        self.assertEqual(self.user.stripe_customer_id, 'cus_new')
        self.assertEqual(set(self.user.stripe_customers.values_list('customer_id', flat=True)), {'cus_pro', 'cus_new'})
        self.assertEqual(Subscription.objects.get().stripe_subscription_id, 'sub_link')

    @patch('billing.views._stripe_request')
    def test_signed_link_webhook_can_match_user_before_browser_returns(self, stripe):
        stripe.side_effect = self.link_provider_response
        body = json.dumps({'type': 'checkout.session.completed', 'data': {'object': self.payment_link_session()}}).encode()
        timestamp = str(int(time.time()))
        signature = hmac.new(b'whsec_fake', timestamp.encode() + b'.' + body, hashlib.sha256).hexdigest()
        response = Client(enforce_csrf_checks=True).post(reverse('stripe_webhook'), body,
            content_type='application/json', HTTP_STRIPE_SIGNATURE=f't={timestamp},v1={signature}')
        self.assertEqual(response.status_code, 200)
        self.assertEqual(Subscription.objects.get().user_id, self.user.pk)

    @patch('billing.views._stripe_request')
    def test_other_account_cannot_claim_a_link_session(self, stripe):
        other = get_user_model().objects.create_user(email='someoneelse@example.com')
        self.client.force_login(other)
        stripe.return_value = self.payment_link_session()
        self.assertEqual(self.client.get(reverse('upgrade_pro'), {'session_id': 'cs_test_link'}).status_code, 502)
        other.refresh_from_db()
        self.assertIsNone(other.stripe_customer_id)
        self.assertFalse(StripeCustomer.objects.exists())

    @patch('billing.views._stripe_request')
    def test_customer_already_owned_by_someone_else_is_rejected(self, stripe):
        get_user_model().objects.create_user(email='owner@example.com', stripe_customer_id='cus_new')
        stripe.return_value = self.payment_link_session()
        self.assertEqual(self.client.get(reverse('upgrade_pro'), {'session_id': 'cs_test_link'}).status_code, 502)
        self.user.refresh_from_db()
        self.assertEqual(self.user.stripe_customer_id, 'cus_pro')


@override_settings(STRIPE_SECRET_KEY='sk_test_fake')
class CancelProTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.user = get_user_model().objects.create_user(email='cancel@example.com', stripe_customer_id='cus_cancel')
        cls.plan = Plan.objects.create(name='StudyPath Pro', price_cents=999, stripe_price_id='price_pro')

    def setUp(self):
        self.client.force_login(self.user)
        self.subscription = {
            'id': 'sub_current', 'customer': 'cus_cancel', 'status': 'active', 'created': 1793318400,
            'latest_invoice': {'status': 'paid'}, 'cancel_at_period_end': False,
            'items': {'data': [{'price': {'id': 'price_pro'},
                               'current_period_start': 1793318400, 'current_period_end': 1795996800}]},
        }
        self.ending = {**self.subscription, 'cancel_at_period_end': True}

    @patch('billing.views._stripe_request')
    def test_cancel_preserves_pro_until_period_end_and_ignores_client_ids(self, stripe):
        stripe.side_effect = [{'data': [self.subscription]}, self.ending, {'data': [self.ending]}]
        response = self.client.post(reverse('cancel_pro'), {
            'confirmation': 'cancel', 'subscription': 'sub_other', 'customer': 'cus_other',
        })
        self.assertEqual(response.status_code, 200)
        self.assertEqual(stripe.call_args_list[1].args, ('subscriptions/sub_current', {'cancel_at_period_end': 'true'}))
        self.assertTrue(response.json()['subscription']['is_pro'])
        self.assertFalse(response.json()['subscription']['can_cancel'])
        stored = Subscription.objects.get()
        self.assertEqual(stored.status, 'active')
        self.assertTrue(stored.cancel_at_period_end)
        self.assertEqual(stored.user_id, self.user.pk)
        self.assertIn('no-store', response.headers['Cache-Control'])

    @patch('billing.views._stripe_request')
    def test_repeated_cancellation_does_not_send_another_update(self, stripe):
        stripe.return_value = {'data': [self.ending]}
        response = self.client.post(reverse('cancel_pro'), {'confirmation': 'cancel'})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(stripe.call_count, 1)
        self.assertTrue(response.json()['subscription']['cancel_at_period_end'])

    @patch('billing.views._stripe_request')
    def test_no_subscription_or_other_customer_cannot_be_canceled(self, stripe):
        for subscriptions in [[], [{**self.subscription, 'customer': 'cus_other'}],
                              [{**self.subscription, 'status': 'canceled'}],
                              [{**self.subscription, 'status': 'incomplete'}]]:
            with self.subTest(subscriptions=subscriptions):
                stripe.reset_mock()
                stripe.return_value = {'data': subscriptions}
                response = self.client.post(reverse('cancel_pro'), {'confirmation': 'cancel'})
                self.assertEqual(response.status_code, 409)
                self.assertEqual(stripe.call_count, 1)

    @patch('billing.views._stripe_request')
    def test_unlinked_user_cannot_cancel_anyone_else(self, stripe):
        self.user.stripe_customer_id = None
        self.user.save(update_fields=['stripe_customer_id'])
        self.assertEqual(self.client.post(reverse('cancel_pro'), {'confirmation': 'cancel'}).status_code, 409)
        stripe.assert_not_called()

    @patch('billing.views._stripe_request')
    def test_confirmation_authentication_post_and_csrf_are_required(self, stripe):
        self.assertEqual(self.client.get(reverse('cancel_pro')).status_code, 405)
        self.assertEqual(self.client.post(reverse('cancel_pro')).status_code, 400)
        client = Client(enforce_csrf_checks=True)
        client.force_login(self.user)
        self.assertEqual(client.post(reverse('cancel_pro'), {'confirmation': 'cancel'}).status_code, 403)
        self.client.logout()
        self.assertEqual(self.client.post(reverse('cancel_pro'), {'confirmation': 'cancel'}).status_code, 302)
        stripe.assert_not_called()

    @patch('billing.views._stripe_request')
    def test_timeout_does_not_claim_cancellation_succeeded(self, stripe):
        stripe.side_effect = [{'data': [self.subscription]}, TimeoutError()]
        response = self.client.post(reverse('cancel_pro'), {'confirmation': 'cancel'})
        self.assertEqual(response.status_code, 502)
        self.assertIn('Refresh your profile', response.json()['error'])
        self.assertFalse(Subscription.objects.filter(cancel_at_period_end=True).exists())

    @patch('billing.views._stripe_request')
    def test_cancellation_must_be_confirmed_by_stripe(self, stripe):
        stripe.side_effect = [{'data': [self.subscription]}, self.ending, {'data': [self.subscription]}]
        self.assertEqual(self.client.post(reverse('cancel_pro'), {'confirmation': 'cancel'}).status_code, 502)
        self.assertFalse(Subscription.objects.filter(cancel_at_period_end=True).exists())

    @patch('billing.views._stripe_request')
    def test_refresh_keeps_pro_while_scheduled_then_shows_canceled(self, stripe):
        stripe.return_value = {'data': [self.ending]}
        response = self.client.get(reverse('upgrade_pro'))
        self.assertTrue(response.json()['subscription']['is_pro'])
        self.assertFalse(response.json()['can_upgrade'])
        stripe.return_value = {'data': [{**self.ending, 'status': 'canceled', 'cancel_at_period_end': False}]}
        response = self.client.get(reverse('upgrade_pro'))
        self.assertFalse(response.json()['subscription']['is_pro'])
        self.assertTrue(response.json()['can_upgrade'])
        self.assertEqual(Subscription.objects.get().status, 'canceled')
