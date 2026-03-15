import json
import logging
import os
from datetime import datetime, timedelta
from urllib import error, request
from zoneinfo import ZoneInfo

from django.conf import settings

from dasapp.models import Appointment

logger = logging.getLogger(__name__)

BOOKED_STATUSES = ("0", "Approved", "Completed")


def _parse_appointment_window(date_str, time_str):
    """Return timezone-aware appointment start/end datetimes."""
    tz = ZoneInfo(getattr(settings, "APPOINTMENT_TIMEZONE", settings.TIME_ZONE))
    for fmt in ("%Y-%m-%d %H:%M", "%Y-%m-%d %H:%M:%S"):
        try:
            start = datetime.strptime(f"{date_str} {time_str}", fmt).replace(tzinfo=tz)
            break
        except ValueError:
            continue
    else:
        raise ValueError("Invalid date/time format for appointment")

    slot_minutes = max(1, int(getattr(settings, "APPOINTMENT_SLOT_MINUTES", 30)))
    end = start + timedelta(minutes=slot_minutes)
    return start, end


def has_local_slot_conflict(doctor_id, date_str, time_str, exclude_appointment_id=None):
    qs = Appointment.objects.filter(
        doctor_id_id=doctor_id,
        date_of_appointment=date_str,
        time_of_appointment=time_str,
        status__in=BOOKED_STATUSES,
    )
    if exclude_appointment_id is not None:
        qs = qs.exclude(id=exclude_appointment_id)
    return qs.exists()


def _get_google_service():
    try:
        from google.oauth2 import service_account
        from googleapiclient.discovery import build
    except Exception as exc:
        raise RuntimeError(
            "Google client library missing. Install google-api-python-client and google-auth."
        ) from exc

    cred_file = getattr(settings, "GOOGLE_SERVICE_ACCOUNT_FILE", "")
    if not cred_file or not os.path.exists(cred_file):
        raise RuntimeError("GOOGLE_SERVICE_ACCOUNT_FILE is missing or invalid.")

    scopes = ["https://www.googleapis.com/auth/calendar"]
    credentials = service_account.Credentials.from_service_account_file(
        cred_file,
        scopes=scopes,
    )
    return build("calendar", "v3", credentials=credentials)


def is_google_slot_available(doctor_email, date_str, time_str):
    """
    Return (is_available, message).
    If integration is disabled, this returns (True, "").
    """
    if not getattr(settings, "GOOGLE_CALENDAR_ENABLED", False):
        return True, ""

    try:
        start, end = _parse_appointment_window(date_str, time_str)
        calendar_id = getattr(settings, "GOOGLE_CALENDAR_ID", "") or doctor_email
        if not calendar_id:
            return False, "Google Calendar ID is not configured."

        service = _get_google_service()
        body = {
            "timeMin": start.isoformat(),
            "timeMax": end.isoformat(),
            "timeZone": getattr(settings, "APPOINTMENT_TIMEZONE", settings.TIME_ZONE),
            "items": [{"id": calendar_id}],
        }
        resp = service.freebusy().query(body=body).execute()
        busy = resp.get("calendars", {}).get(calendar_id, {}).get("busy", [])
        if busy:
            return False, "This slot is already booked. Please choose another time."
        return True, ""
    except Exception as exc:
        logger.exception("Google Calendar slot check failed: %s", exc)
        return False, f"Google Calendar check failed: {exc}"


def create_google_calendar_event(appointment):
    """
    Return (ok, value). On success value is event link, else value is error message.
    """
    if not getattr(settings, "GOOGLE_CALENDAR_ENABLED", False):
        return True, ""

    try:
        start, end = _parse_appointment_window(
            appointment.date_of_appointment, appointment.time_of_appointment
        )
        doctor_email = (
            appointment.doctor_id.admin.email
            if appointment.doctor_id and appointment.doctor_id.admin
            else ""
        )
        patient_email = (
            appointment.pat_id.admin.email
            if appointment.pat_id and appointment.pat_id.admin
            else ""
        )
        calendar_id = getattr(settings, "GOOGLE_CALENDAR_ID", "") or doctor_email
        if not calendar_id:
            return False, "Google Calendar ID is not configured."

        service = _get_google_service()
        event = {
            "summary": f"Doctor Appointment #{appointment.appointmentnumber}",
            "description": (
                f"Patient: {appointment.pat_id.admin.first_name} "
                f"{appointment.pat_id.admin.last_name}\n"
                f"Doctor: {appointment.doctor_id.admin.first_name} "
                f"{appointment.doctor_id.admin.last_name}\n"
                f"Message: {appointment.additional_msg or ''}"
            ),
            "start": {
                "dateTime": start.isoformat(),
                "timeZone": getattr(settings, "APPOINTMENT_TIMEZONE", settings.TIME_ZONE),
            },
            "end": {
                "dateTime": end.isoformat(),
                "timeZone": getattr(settings, "APPOINTMENT_TIMEZONE", settings.TIME_ZONE),
            },
            "attendees": [
                {"email": doctor_email},
                {"email": patient_email},
            ],
        }
        created = (
            service.events()
            .insert(calendarId=calendar_id, body=event, sendUpdates="all")
            .execute()
        )
        return True, created.get("htmlLink", "")
    except Exception as exc:
        logger.exception("Google Calendar event creation failed: %s", exc)
        return False, str(exc)


def _send_resend_email(to_email, subject, html):
    api_key = getattr(settings, "RESEND_API_KEY", "")
    from_email = getattr(settings, "RESEND_FROM_EMAIL", "")
    reply_to = getattr(settings, "RESEND_REPLY_TO", "")
    if not api_key or not from_email:
        return False, "RESEND_API_KEY or RESEND_FROM_EMAIL is missing."

    payload = {
        "from": from_email,
        "to": [to_email],
        "subject": subject,
        "html": html,
    }
    if reply_to:
        payload["reply_to"] = reply_to

    req = request.Request(
        url="https://api.resend.com/emails",
        data=json.dumps(payload).encode("utf-8"),
        headers={
            "Authorization": f"Bearer {api_key}",
            "Content-Type": "application/json",
        },
        method="POST",
    )
    try:
        with request.urlopen(req, timeout=20) as resp:
            if 200 <= resp.status < 300:
                return True, ""
            return False, f"Unexpected email response status {resp.status}"
    except error.HTTPError as exc:
        body = exc.read().decode("utf-8", errors="ignore")
        return False, f"HTTP {exc.code}: {body}"
    except Exception as exc:
        return False, str(exc)


def send_confirmation_emails_serverless(appointment, event_link=""):
    """
    Send confirmation emails to doctor and patient.
    Return (ok, message).
    """
    if not getattr(settings, "SERVERLESS_EMAIL_ENABLED", False):
        return True, ""

    doctor_email = (
        appointment.doctor_id.admin.email
        if appointment.doctor_id and appointment.doctor_id.admin
        else ""
    )
    patient_email = (
        appointment.pat_id.admin.email
        if appointment.pat_id and appointment.pat_id.admin
        else ""
    )
    recipients = [email for email in {doctor_email, patient_email} if email]
    if not recipients:
        return False, "Doctor or patient email is missing."

    subject = f"Appointment Confirmed #{appointment.appointmentnumber}"
    event_line = f"<p>Google Calendar: <a href='{event_link}'>{event_link}</a></p>" if event_link else ""
    html = f"""
        <h2>Appointment Confirmed</h2>
        <p>Appointment Number: <strong>{appointment.appointmentnumber}</strong></p>
        <p>Date: {appointment.date_of_appointment}</p>
        <p>Time: {appointment.time_of_appointment}</p>
        <p>Doctor: {appointment.doctor_id.admin.first_name} {appointment.doctor_id.admin.last_name}</p>
        <p>Patient: {appointment.pat_id.admin.first_name} {appointment.pat_id.admin.last_name}</p>
        {event_line}
    """

    failed = []
    for email in recipients:
        ok, msg = _send_resend_email(email, subject, html)
        if not ok:
            failed.append(f"{email}: {msg}")

    if failed:
        return False, " | ".join(failed)
    return True, ""


def send_test_email_serverless(to_email):
    """Send a one-click test email to validate serverless email config."""
    if not getattr(settings, "SERVERLESS_EMAIL_ENABLED", False):
        return False, "SERVERLESS_EMAIL_ENABLED is false."
    if not to_email:
        return False, "Recipient email is missing."

    subject = "HMS Serverless Email Test"
    html = """
        <h2>Serverless Email Test</h2>
        <p>Your serverless email integration is working.</p>
    """
    return _send_resend_email(to_email, subject, html)
