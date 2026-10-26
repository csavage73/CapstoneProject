# StudyPath wireframes

Clickable HTML mockups of the student interface. They use made-up sample data and need no server:
open `login.html` in a browser (or open any page) and click through. Fonts load from Google Fonts, so
use an internet connection for the intended look.

## Flow
login.html -> dashboard.html
signup.html -> onboarding.html (diagnostic) -> scores -> payment (Pro) -> about.html -> dashboard.html
(scores and payment screens are not designed yet; see below)

| Page | What it shows |
|---|---|
| login.html, signup.html | Account screens |
| onboarding.html | 5 steps: exam, free times and weekly goal, exam date and target score, diagnostic choice (with or without Science), weekly timed test day. Ends with the generated plan preview. |
| about.html | Shown right after payment: year in school (required) and school name (optional), with a Skip link. Both can be edited later in profile.html |
| dashboard.html | Today's study path with a timed session screen, goal and weekly progress, streak, countdown, score |
| plan.html | Week-by-week study plan |
| practice.html | Drills by question type (drill time counts as extra study time) |
| log.html, history.html | Daily log and history calendar |
| profile.html | Profile and settings: account (including year in school, school name and a Dewey mood picture), exam plan (including the Science switch), subscription, preferences, feedback, delete account |

## Not designed yet
- Diagnostic test screen and the scores screen shown right after it
- Payment screen (students must subscribe to Pro to enter the site). Suggested: an "I am 18 or older, or a parent or guardian is approving this payment" checkbox
- Analytics and scores page, Dewey chat page, weekly timed test screen

## Notes
- Billing is a UI mockup. No payment is taken anywhere.
- The numbers (score 24, 52 days, 112 of 171 correct) are sample data.
- The working Django version of the dashboard lives in `studypath_ui/` (see its README).
