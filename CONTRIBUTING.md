# Working on StudyPath

This is for the StudyPath team. Set the project up with the [README](README.md) first.

## Team keys

Get the Stripe **test** keys (`STRIPE_PUBLISHABLE_KEY`, `STRIPE_SECRET_KEY`) from the team
privately and put them in your own `.env`. Never commit them. The Payment Link and price
in `studypath_project/settings.py` belong to the team's Stripe test account, so payments
only work with those keys.

## Every time you pull

```powershell
git pull
pip install -r requirements.txt   # only if requirements.txt changed
python manage.py migrate
python manage.py seed_act         # only if the question file changed
```

If Git says "invalid reference" for someone's new branch, run `git fetch` first.

Run `python manage.py test` before you push.

## Stripe webhooks (local)

Webhooks let Stripe tell Django about payments and subscription changes without waiting
for the student to come back to the site. The endpoint is
`http://127.0.0.1:8000/billing/webhook/`. The Stripe CLI forwards events to localhost, so
you don't need a public URL or a webhook registered in the Stripe Dashboard.

1. **Install the Stripe CLI** once (this command needs Node.js/npm; other options are at
   <https://docs.stripe.com/cli/install>):

   ```powershell
   npm install -g @stripe/cli
   stripe version
   ```

2. **Log in** to the team's Stripe test account/sandbox, the same one the app's test API
   keys, Payment Link and prices belong to. Each teammate logs in on their own machine.

   ```powershell
   stripe login
   ```

3. **Start forwarding** in a separate terminal and keep it running while testing. Don't
   add `--live`.

   ```powershell
   stripe listen --events checkout.session.completed,checkout.session.async_payment_succeeded,customer.subscription.created,customer.subscription.updated,customer.subscription.deleted,invoice.paid,invoice.payment_failed --forward-to http://127.0.0.1:8000/billing/webhook/
   ```

4. **Copy the `whsec_...` value** the listener prints into your own `.env`:

   ```
   STRIPE_WEBHOOK_SECRET=whsec_your_cli_value_here
   ```

   - Leave no spaces before or after the value, including after the `=`. Extra whitespace
     has caused every webhook to return 400 before.
   - Use the CLI signing secret, not a Dashboard endpoint secret or an API key.
   - Each teammate uses the secret printed by their own listener.
   - Never commit `.env` or show secret values in screenshots, logs or chat.

5. **Restart Django** fully (Ctrl+C, then `python manage.py runserver` in your activated
   virtual environment) after saving `.env`. Keep both Django and the listener running,
   and restart the listener each development session.

6. **Check that it works:**
   - Make a test payment through the app's payment/upgrade button. That button includes
     the reference that links checkout to the app account; opening the bare Payment Link
     doesn't.
   - In the CLI, look for `checkout.session.completed` with a 200 response.
   - Check that the right app account now shows Pro.
   - Cancel the linked test subscription and look for `customer.subscription.updated`
     with a 200 response.
   - "Cancel scheduled" is expected for end-of-period cancellation: Pro stays active until
     the paid period ends, and `customer.subscription.deleted` is sent when it actually
     ends.

   A 200 means the handler acknowledged the event, but check the account state as well.
   Refreshing the profile can sync with Stripe on its own, so a change in the UI alone
   doesn't prove webhook delivery worked.

### Webhook troubleshooting

| Response | Cause and fix |
|---|---|
| 400 | Check Django's `Stripe webhook rejected:` message; it tells signature mismatches, timestamp problems and malformed requests apart. Compare the CLI secret with `.env`, remove extra whitespace, then restart Django. Keep your computer clock accurate, since signatures have a five-minute tolerance. |
| 503 | `STRIPE_WEBHOOK_SECRET` is missing from Django's configuration. |
| 502 | The signature was fine but processing the subscription failed. Check the Stripe API configuration, the connection and the Pro plan row from README setup step 6. |
| Connection refused | Django must be running on port 8000. |
| 404 | Use `/billing/webhook/` with the trailing slash, not `/webhook/`. |
| 405 in a browser | Expected. The endpoint accepts POST, not a browser's GET. |

Stripe CLI reference: <https://docs.stripe.com/cli/listen>

## Where things live

| What | Where |
|---|---|
| Pages and routing | `studypath_ui/views.py`, `studypath_ui/urls.py`, `studypath_ui/templates/studypath/` |
| Login / signup | `core/views.py` (the `accounts` app's views are an old, unused copy) |
| Baseline exam rules | `assessments/baseline.py` |
| Practice drills | `assessments/practice.py` |
| Weekly study plan | `planning/weekly_plan.py` |
| Test scores page | `progress/score_history.py` |
| Paywall check | `billing/access.py` (Stripe itself: `billing/views.py`) |
| Question bank | `catalog/data/act_sample_questions.json`, loaded by `seed_act` |
| Tests | Each app's `tests.py` |
| Mockups | `wireframes/kendra/`, `wireframes/kirubel/` (reference only; Django doesn't serve them) |

## Adding questions

Add them to `act_sample_questions.json`. Each question needs one category, one topic and
4 choices, and `"answer"` is the position of the right choice counting from 0. Then run
`python manage.py seed_act`.

`seed_act` only **adds** questions. To fix or retire one, use the admin, and uncheck
`is_active` rather than deleting it.
