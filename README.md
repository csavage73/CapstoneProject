# StudyPath

StudyPath is a Django web app for ACT prep. A student takes a baseline exam, and after
subscribing to Pro gets a personalized weekly study plan, practice drills, timed tests,
score history and Dewey, an AI chat assistant.

## How a student moves through the app

```
signup -> onboarding -> baseline exam -> results -> "Unlock my plan" -> payment
       -> Stripe Checkout -> back to StudyPath -> About you -> dashboard
```

The dashboard sends you to the first step you haven't finished. If a page keeps
redirecting you, an earlier step isn't done yet.

## What you need

- Python 3.12 or newer (Django 6 needs it). We use 3.13.
- PostgreSQL (we use version 18). pgAdmin, which comes with it, is the easiest way to
  create the database.
- Git.

Only the database is required. Payments and Dewey need API keys, but the site runs
without them:

| Feature | Needs | Without it |
|---|---|---|
| Everything else | PostgreSQL | Required |
| Paying for Pro | The team's Stripe test keys | The payment page says subscriptions are unavailable. [Grant yourself Pro](#getting-past-the-paywall) instead. |
| Dewey (chat) | A free Gemini API key | Dewey says it isn't available. |

## Setup

Commands are for Windows PowerShell; Mac/Linux differences are noted.

### 1. Get the code

```powershell
git clone https://github.com/csavage73/CapstoneProject.git
cd CapstoneProject
```

Run every command below from this folder (the one with `manage.py`).

### 2. Create a virtual environment and install packages

```powershell
python -m venv .venv
.venv\Scripts\Activate.ps1        # Mac/Linux: source .venv/bin/activate
pip install -r requirements.txt
```

If PowerShell blocks `Activate.ps1`, run this once:

### 3. Create an empty database

In pgAdmin: **Servers > PostgreSQL > Databases > right-click > Create > Database**.
Name it anything, for example `studypath`.

### 4. Create your `.env` file

`.env` holds your own passwords. It's ignored by Git, so never commit it.

```powershell
copy .env.example .env            
```

Then edit it:

| Variable | What to put there |
|---|---|
| `DATABASE_URL` | **Required.** `postgres://postgres:YOUR_PG_PASSWORD@localhost:5432/studypath`, using your PostgreSQL password and database name. |
| `GEMINI_API_KEY` | Optional, for Dewey. Make a free key at <https://aistudio.google.com/apikey>. If you don't have one, clear the placeholder so the line reads `GEMINI_API_KEY=`. |
| `STRIPE_PUBLISHABLE_KEY`, `STRIPE_SECRET_KEY` | Optional. Payments are tied to the team's Stripe test account, so these only work with the team's test keys. Leave them blank otherwise. |
| `STRIPE_WEBHOOK_SECRET` | Optional. Team developers only; see [CONTRIBUTING.md](CONTRIBUTING.md). |

### 5. Build the tables and load the question bank

```powershell
python manage.py migrate
python manage.py seed_act
```

`seed_act` loads the ACT exam, sections, topics.

### 6. Create the Pro plan

The payment page needs a plan in the database. Open the Django shell:

```powershell
python manage.py shell
```

Then paste:

```python
from django.conf import settings
from billing.models import Plan
Plan.objects.update_or_create(name="StudyPath Pro", defaults={
    "stripe_price_id": settings.STRIPE_PRO_PAYMENT_LINK_PRICE_ID,
    "price_cents": 999, "currency": "USD", "billing_interval": "monthly", "is_active": True})
exit()
```

### 7. Create an admin login

```powershell
python manage.py createsuperuser
```

The admin site is at <http://127.0.0.1:8000/admin/>.

### 8. Start the site

```powershell
python manage.py runserver
```

Open <http://127.0.0.1:8000/>, sign up, and go through onboarding and the baseline exam.

## Getting past the paywall

After the baseline exam, the app asks for a Pro subscription before showing your results
and plan.

**With the team's Stripe test keys:** tick the 18+ box, click **Pay**, and use card
`4242 4242 4242 4242` with any future date, any CVC and any ZIP. It's test mode, so no
real money is charged, and Stripe sends you back to the site when you're done.

**Without them:** give your account Pro from the shell. Run `python manage.py shell` and
paste this, using the email you signed up with:

```python
from datetime import timedelta
from django.contrib.auth import get_user_model
from django.utils import timezone
from billing.models import Plan, Subscription
user = get_user_model().objects.get(email="you@example.com")
now = timezone.now()
Subscription.objects.create(user=user, plan=Plan.objects.get(name="StudyPath Pro"),
    status="active", current_period_start=now, current_period_end=now + timedelta(days=30))
exit()
```

Reload the payment page and it moves on to the next step. Pro lasts 30 days; run the
snippet again after that.

## Running the tests

```powershell
python manage.py test
```

All tests should pass. They create their own temporary database, so they never touch
your data.

## If something breaks

| Symptom | Fix |
|---|---|
| Can't connect to the database | Check `DATABASE_URL` in `.env` and that PostgreSQL is running. |
| `relation ... does not exist` or a missing column | `python manage.py migrate` |
| Practice page or exam has no questions | `python manage.py seed_act` |
| Payment page says the Pro plan isn't configured | Do [setup step 6](#6-create-the-pro-plan). |
| Stuck being redirected (onboarding, baseline, payment) | Finish that step; that's the flow working as intended. |

