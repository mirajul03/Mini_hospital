# Google Calendar + Serverless Email Setup

## 1) Google Calendar (slot blocking + event creation)

Set these environment variables before running Django:

- `GOOGLE_CALENDAR_ENABLED=true`
- `GOOGLE_SERVICE_ACCOUNT_FILE=C:\path\to\service-account.json`
- `GOOGLE_CALENDAR_ID=your_calendar_id@group.calendar.google.com`
- `APPOINTMENT_SLOT_MINUTES=30`
- `APPOINTMENT_TIMEZONE=Asia/Kolkata`

Install dependencies:

```bash
pip install google-api-python-client google-auth
```

Notes:

- Share your target Google Calendar with the service-account email (from the JSON file).
- If calendar check fails while enabled, booking will be blocked with an error message.

## 2) Serverless email (Resend API)

Set:

- `SERVERLESS_EMAIL_ENABLED=true`
- `RESEND_API_KEY=re_...`
- `RESEND_FROM_EMAIL=HMS <no-reply@yourdomain.com>`
- `RESEND_REPLY_TO=support@yourdomain.com` (optional)

No extra dependency is required for this project (uses Python stdlib HTTP).

## 3) Current behavior in code

- Patient booking:
  - Blocks duplicate local slot for same doctor/date/time.
  - Optionally checks Google Calendar free/busy.
- Doctor approval (`Approved`):
  - Re-checks slot conflict.
  - Optionally creates Google Calendar event.
  - Optionally sends confirmation email to doctor + patient.
