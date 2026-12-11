# machmate-backend

## Phone OTP delivery

Signup and password recovery use phone verification via the NinzaSMS WhatsApp route and also attempt the VPS WhatsApp bot, matching the integration in the ESP backend. Configure these values in the private `.env` or Gunicorn environment:

- `NINZASMS_API_KEY`
- `NINZASMS_SENDER_ID`
- `NINZASMS_URL=https://ninzasms.in.net/auth/send_sms`
- `WHATSAPP_BOT_URL=http://localhost:3001/send`

The VPS bot must be running on port 3001 and reachable from Gunicorn. OTPs are stored in the database with separate signup and password-reset purposes and expire after five minutes. Signup is rejected unless the phone OTP has been verified. Password recovery reports when no MachMate account is linked to the entered phone number.

A migration adds the phone OTP table. Run `python manage.py migrate` from this directory after deploying the backend code and before using phone verification.

## Email settings

The password reset flow no longer relies on email OTP. The existing SMTP settings remain for welcome messages and other email features. Configure `EMAIL_HOST`, `EMAIL_PORT`, `EMAIL_USE_TLS`, `EMAIL_HOST_USER`, `EMAIL_HOST_PASSWORD`, and `DEFAULT_FROM_EMAIL`. Keep `.env` private; it is excluded from source control.
