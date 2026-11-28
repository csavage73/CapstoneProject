import re

from django.core import mail
from django.test import Client, TestCase
from django.contrib.auth import get_user_model
from django.contrib.messages import get_messages
from django.urls import reverse
from django.utils import timezone
from datetime import timedelta
from assessments.models import TestAttempt
from billing.models import Plan, Subscription, Transaction
from catalog.models import Exam
from planning.models import Note, StudyProfile


def finish_onboarding_and_baseline(user):
    """The Profile page needs onboarding and the baseline done first (the page guard), so
    give the student a study profile and a finished baseline attempt."""
    exam, _ = Exam.objects.get_or_create(code='ACT', defaults={'name': 'ACT', 'min_score': 1, 'max_score': 36})
    StudyProfile.objects.create(user=user, exam=exam, target_score=30, weekly_study_hours=6,
                                exam_date=timezone.localdate() + timedelta(days=60))
    TestAttempt.objects.create(user=user, exam=exam, attempt_type=TestAttempt.AttemptType.DIAGNOSTIC,
                               question_count=0, completed_at=timezone.now(), score=1)


class SignupTests(TestCase):
    def setUp(self):
        self.data = {
            'email': 'student@example.com',
            'display_name': 'Student',
            'password': 'Cedar!River42Moon',
            'password_confirm': 'Cedar!River42Moon',
        }

    def test_signup_normalizes_input_logs_in_and_starts_onboarding(self):
        self.data.update(email='  student@EXAMPLE.COM  ', display_name=' Student ')
        response = self.client.post(reverse('signup'), self.data)
        self.assertRedirects(response, reverse('studypath:onboarding'), fetch_redirect_response=False)
        user = get_user_model().objects.get()
        self.assertEqual(user.email, 'student@example.com')
        self.assertEqual(user.display_name, 'Student')
        self.assertTrue(user.check_password(self.data['password']))
        self.assertEqual(self.client.session['_auth_user_id'], str(user.pk))

    def test_display_name_is_optional(self):
        del self.data['display_name']
        self.client.post(reverse('signup'), self.data)
        self.assertEqual(get_user_model().objects.get().display_name, '')

    def test_invalid_fields_do_not_create_account(self):
        cases = [
            ({'email': ''}, 'This field is required.'),
            ({'email': 'invalid'}, 'Enter a valid email address.'),
            ({'email': 'a' * 244 + '@example.com'}, 'at most 255 characters'),
            ({'display_name': 'a' * 256}, 'at most 255 characters'),
            ({'password': '', 'password_confirm': ''}, 'This field is required.'),
            ({'password_confirm': ''}, 'This field is required.'),
            ({'password_confirm': 'different'}, "Passwords don't match."),
        ]
        for changes, error in cases:
            with self.subTest(changes=changes):
                response = self.client.post(reverse('signup'), {**self.data, **changes})
                self.assertEqual(response.status_code, 200)
                self.assertIn(error, ' '.join(str(message) for message in get_messages(response.wsgi_request)))
                self.assertFalse(get_user_model().objects.exists())
                self.assertNotIn('_auth_user_id', self.client.session)

    def test_configured_password_rules_are_enforced(self):
        for password in ['Ab!2', 'password', '839201746583', 'student@example.com']:
            with self.subTest(password=password):
                response = self.client.post(reverse('signup'), {
                    **self.data, 'password': password, 'password_confirm': password,
                })
                self.assertEqual(response.status_code, 200)
                self.assertFalse(get_user_model().objects.exists())

    def test_duplicate_email_is_case_insensitive(self):
        get_user_model().objects.create_user(email='Student@example.com', password='Existing!Pass42')
        response = self.client.post(reverse('signup'), self.data)
        self.assertContains(response, 'An account with that email already exists.')
        self.assertEqual(get_user_model().objects.count(), 1)
        self.assertNotIn('_auth_user_id', self.client.session)

    def test_errors_preserve_name_and_email_but_not_password(self):
        response = self.client.post(reverse('signup'), {**self.data, 'password_confirm': 'different'})
        self.assertContains(response, 'value="student@example.com"')
        self.assertContains(response, 'value="Student"')
        self.assertNotContains(response, self.data['password'])


class LoginTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.password = ' Cedar!River42Moon '
        cls.user = get_user_model().objects.create_user(
            email='Student@example.com', password=cls.password,
        )

    def test_login_accepts_email_case_and_surrounding_spaces(self):
        response = self.client.post(reverse('login'), {
            'email': '  STUDENT@EXAMPLE.COM  ', 'password': self.password,
        })
        self.assertRedirects(response, reverse('studypath:dashboard'), fetch_redirect_response=False)
        self.assertEqual(self.client.session['_auth_user_id'], str(self.user.pk))

    def test_invalid_credentials_use_same_error_and_do_not_log_in(self):
        cases = [
            {},
            {'email': 'Student@example.com'},
            {'email': '', 'password': self.password},
            {'email': 'invalid', 'password': self.password},
            {'email': 'a' * 244 + '@example.com', 'password': self.password},
            {'email': 'missing@example.com', 'password': self.password},
            {'email': 'Student@example.com', 'password': 'wrong'},
            {'email': 'Student@example.com', 'password': self.password.strip()},
        ]
        for data in cases:
            with self.subTest(data=data):
                response = self.client.post(reverse('login'), data)
                self.assertContains(response, 'Invalid email or password.')
                self.assertNotIn('_auth_user_id', self.client.session)

    def test_inactive_account_cannot_log_in(self):
        self.user.is_active = False
        self.user.save(update_fields=['is_active'])
        response = self.client.post(reverse('login'), {
            'email': self.user.email, 'password': self.password,
        })
        self.assertContains(response, 'Invalid email or password.')
        self.assertNotIn('_auth_user_id', self.client.session)

    def test_ambiguous_legacy_emails_do_not_select_an_account(self):
        get_user_model().objects.create_user(email='student@example.com', password=self.password)
        response = self.client.post(reverse('login'), {
            'email': self.user.email, 'password': self.password,
        })
        self.assertContains(response, 'Invalid email or password.')
        self.assertNotIn('_auth_user_id', self.client.session)

    def test_failed_login_preserves_email_but_not_password(self):
        response = self.client.post(reverse('login'), {
            'email': self.user.email, 'password': 'Wrong!Secret42',
        })
        self.assertContains(response, 'value="Student@example.com"')
        self.assertNotContains(response, 'Wrong!Secret42')


class LogoutTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.user = get_user_model().objects.create_user(
            email='student@example.com', password='Cedar!River42Moon',
        )
        finish_onboarding_and_baseline(cls.user)

    def test_logout_clears_session_and_redirects_to_login(self):
        self.client.force_login(self.user)
        session = self.client.session
        session['study_data'] = 'previous user data'
        session.save()
        old_session_key = session.session_key
        response = self.client.post(reverse('logout'))
        self.assertRedirects(response, reverse('login'))
        self.assertNotIn('_auth_user_id', self.client.session)
        self.assertNotIn('study_data', self.client.session)
        self.assertFalse(session.exists(old_session_key))

    def test_get_does_not_log_user_out(self):
        self.client.force_login(self.user)
        response = self.client.get(reverse('logout'))
        self.assertEqual(response.status_code, 405)
        self.assertEqual(self.client.session['_auth_user_id'], str(self.user.pk))

    def test_logout_requires_csrf_token(self):
        client = Client(enforce_csrf_checks=True)
        client.force_login(self.user)
        response = client.post(reverse('logout'))
        self.assertEqual(response.status_code, 403)
        self.assertEqual(client.session['_auth_user_id'], str(self.user.pk))

    def test_profile_logout_form_submits_with_csrf(self):
        client = Client(enforce_csrf_checks=True)
        client.force_login(self.user)
        response = client.get(reverse('studypath:profile'))
        self.assertContains(response, 'method="post" action="/logout/"')
        self.assertContains(response, 'name="csrfmiddlewaretoken"')
        response = client.post(reverse('logout'), {
            'csrfmiddlewaretoken': client.cookies['csrftoken'].value,
        })
        self.assertRedirects(response, reverse('login'))
        self.assertNotIn('_auth_user_id', client.session)


class DeleteAccountTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.password = 'Cedar!River42Moon'
        cls.user = get_user_model().objects.create_user(email='delete@example.com', password=cls.password)
        cls.other = get_user_model().objects.create_user(email='other@example.com', password=cls.password)
        finish_onboarding_and_baseline(cls.user)

    def setUp(self):
        self.client.force_login(self.user)
        self.data = {'confirmation': 'DELETE', 'password': self.password}

    def test_deletes_only_current_account_and_related_data_and_ends_session(self):
        note = Note.objects.create(user=self.user, content='My notes')
        other_note = Note.objects.create(user=self.other, content='Other notes')
        response = self.client.post(reverse('delete_account'), {**self.data, 'user_id': self.other.pk})
        self.assertRedirects(response, reverse('login'))
        self.assertFalse(get_user_model().objects.filter(pk=self.user.pk).exists())
        self.assertFalse(Note.objects.filter(pk=note.pk).exists())
        self.assertTrue(get_user_model().objects.filter(pk=self.other.pk).exists())
        self.assertTrue(Note.objects.filter(pk=other_note.pk).exists())
        self.assertNotIn('_auth_user_id', self.client.session)
        response = self.client.post(reverse('login'), {'email': self.user.email, 'password': self.password})
        self.assertContains(response, 'Invalid email or password.')

    def test_password_and_confirmation_are_required(self):
        for data in [{}, {**self.data, 'confirmation': 'delete'},
                     {**self.data, 'password': ''}, {**self.data, 'password': 'wrong'}]:
            with self.subTest(data=data):
                response = self.client.post(reverse('delete_account'), data)
                self.assertEqual(response.status_code, 400)
                self.assertContains(response, 'role="alert"', status_code=400)
                self.assertTrue(get_user_model().objects.filter(pk=self.user.pk).exists())
                self.assertIn('_auth_user_id', self.client.session)

    def test_get_cannot_delete_account(self):
        self.assertEqual(self.client.get(reverse('delete_account')).status_code, 405)
        self.assertTrue(get_user_model().objects.filter(pk=self.user.pk).exists())

    def test_anonymous_request_cannot_delete_account(self):
        self.client.logout()
        response = self.client.post(reverse('delete_account'), self.data)
        self.assertEqual(response.status_code, 302)
        self.assertTrue(get_user_model().objects.filter(pk=self.user.pk).exists())

    def test_csrf_is_required_and_profile_form_can_submit(self):
        client = Client(enforce_csrf_checks=True)
        client.force_login(self.user)
        self.assertEqual(client.post(reverse('delete_account'), self.data).status_code, 403)
        response = client.get(reverse('studypath:profile'))
        self.assertContains(response, 'method="post" action="/account/delete/"')
        response = client.post(reverse('delete_account'), {
            **self.data, 'csrfmiddlewaretoken': client.cookies['csrftoken'].value,
        })
        self.assertRedirects(response, reverse('login'))
        self.assertFalse(get_user_model().objects.filter(pk=self.user.pk).exists())

    def test_protected_billing_records_leave_account_and_data_intact(self):
        plan = Plan.objects.create(name='Pro', price_cents=1000)
        subscription = Subscription.objects.create(
            user=self.user, plan=plan, current_period_start=timezone.now(),
            current_period_end=timezone.now() + timedelta(days=30),
        )
        payment = Transaction.objects.create(subscription=subscription, amount_cents=1000, status='succeeded')
        note = Note.objects.create(user=self.user, content='Keep this')
        response = self.client.post(reverse('delete_account'), self.data)
        self.assertContains(response, 'protected billing records', status_code=409)
        self.assertTrue(get_user_model().objects.filter(pk=self.user.pk).exists())
        self.assertTrue(Note.objects.filter(pk=note.pk).exists())
        self.assertTrue(Transaction.objects.filter(pk=payment.pk).exists())
        self.assertIn('_auth_user_id', self.client.session)


class EditProfileTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.user = get_user_model().objects.create_user(email='profile@example.com', display_name='Original')
        cls.other = get_user_model().objects.create_user(email='other@example.com', display_name='Other')
        finish_onboarding_and_baseline(cls.user)

    def setUp(self):
        self.client.force_login(self.user)
        self.data = {'display_name': ' New name ', 'year_in_school': 'College', 'school_name': ' My school '}

    def test_edits_persist_and_page_shows_real_account(self):
        response = self.client.post(reverse('edit_profile'), self.data)
        self.assertEqual(response.status_code, 200)
        self.user.refresh_from_db()
        self.assertEqual(self.user.display_name, 'New name')
        self.assertEqual(self.user.year_in_school, 'College')
        self.assertEqual(self.user.school_name, 'My school')
        response = self.client.get(reverse('studypath:profile'))
        for text in ['value="New name"', 'value="profile@example.com"', 'value="My school"', '<option selected>College</option>']:
            self.assertContains(response, text)
        self.assertNotContains(response, 'tester@example.com')

    def test_optional_fields_can_be_cleared(self):
        self.client.post(reverse('edit_profile'), self.data)
        response = self.client.post(reverse('edit_profile'), {
            'display_name': '', 'year_in_school': '', 'school_name': '',
        })
        self.assertEqual(response.status_code, 200)
        self.user.refresh_from_db()
        self.assertEqual((self.user.display_name, self.user.year_in_school, self.user.school_name), ('', '', ''))
        self.assertEqual(response.json()['label'], self.user.email)

    def test_invalid_fields_do_not_save_partial_changes(self):
        for changes in [{'display_name': 'x' * 256}, {'school_name': 'x' * 81}, {'year_in_school': 'Invalid'}]:
            with self.subTest(changes=changes):
                response = self.client.post(reverse('edit_profile'), {**self.data, **changes})
                self.assertEqual(response.status_code, 400)
                self.assertIn(next(iter(changes)), response.json()['errors'])
                self.user.refresh_from_db()
                self.assertEqual(self.user.display_name, 'Original')
                self.assertEqual(self.user.school_name, '')

    def test_only_allowed_fields_on_current_account_can_change(self):
        self.client.post(reverse('edit_profile'), {
            **self.data, 'user_id': self.other.pk, 'email': 'changed@example.com',
            'is_admin': 'true', 'password': 'replacement',
        })
        self.user.refresh_from_db()
        self.other.refresh_from_db()
        self.assertEqual(self.user.email, 'profile@example.com')
        self.assertFalse(self.user.is_admin)
        self.assertFalse(self.user.has_usable_password())
        self.assertEqual(self.other.display_name, 'Other')

    def test_login_post_and_csrf_are_required(self):
        self.assertEqual(self.client.get(reverse('edit_profile')).status_code, 405)
        client = Client(enforce_csrf_checks=True)
        client.force_login(self.user)
        self.assertEqual(client.post(reverse('edit_profile'), self.data).status_code, 403)
        client.get(reverse('studypath:profile'))
        response = client.post(reverse('edit_profile'), {
            **self.data, 'csrfmiddlewaretoken': client.cookies['csrftoken'].value,
        })
        self.assertEqual(response.status_code, 200)
        self.client.logout()
        self.assertEqual(self.client.post(reverse('edit_profile'), self.data).status_code, 302)


class PasswordResetTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.password = 'Cedar!River42Moon'
        cls.user = get_user_model().objects.create_user(email='student@example.com', password=cls.password)

    def confirm_path(self, body):
        """The confirm link's path, pulled out of the plain-text email body."""
        match = re.search(r'/password-reset/confirm/[\w-]+/[\w-]+/', body)
        self.assertIsNotNone(match, body)
        return match.group(0)

    def test_reset_page_loads(self):
        response = self.client.get(reverse('password_reset'))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'Reset your password')

    def test_known_email_sends_one_message_with_a_working_link(self):
        response = self.client.post(reverse('password_reset'), {'email': self.user.email})
        self.assertRedirects(response, reverse('password_reset_done'))
        self.assertEqual(len(mail.outbox), 1)
        message = mail.outbox[0]
        self.assertEqual(message.to, [self.user.email])
        self.assertEqual(message.subject, 'Reset your StudyPath password')
        confirm = self.client.get(self.confirm_path(message.body), follow=True)
        self.assertContains(confirm, 'Set a new password')

    def test_unknown_email_gives_the_same_page_and_sends_nothing(self):
        response = self.client.post(reverse('password_reset'), {'email': 'nobody@example.com'})
        self.assertRedirects(response, reverse('password_reset_done'))
        self.assertEqual(len(mail.outbox), 0)

    def test_the_link_lets_the_student_set_a_new_password_and_log_in(self):
        self.client.post(reverse('password_reset'), {'email': self.user.email})
        confirm = self.client.get(self.confirm_path(mail.outbox[0].body), follow=True)
        set_password_url = confirm.redirect_chain[-1][0]  # the one-time "set-password" URL Django swaps the token for
        response = self.client.post(set_password_url, {
            'new_password1': 'NewSecret!99Moon', 'new_password2': 'NewSecret!99Moon',
        })
        self.assertRedirects(response, reverse('password_reset_complete'))
        self.client.logout()
        login = self.client.post(reverse('login'), {'email': self.user.email, 'password': 'NewSecret!99Moon'})
        self.assertRedirects(login, reverse('studypath:dashboard'), fetch_redirect_response=False)

    def test_a_bad_link_shows_an_error_instead_of_the_form(self):
        response = self.client.get(reverse('password_reset_confirm', kwargs={'uidb64': 'bad', 'token': 'bad-token'}))
        self.assertContains(response, "This link no longer works")
        self.assertNotContains(response, 'Set new password')
