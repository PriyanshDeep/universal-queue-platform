QUEUEFLOW — Integrated Flask MVP

1. Install Python 3.11+.
2. Open Command Prompt in the folder containing queueflow_app.py.
3. Install dependencies:
   py -m pip install -r requirements_queueflow.txt
4. Run:
   py queueflow_app.py
5. Open:
   http://127.0.0.1:5000

Create a workspace, then configure:
- Business settings and weekly working days
- Holiday / special-opening dates
- Services and daily capacity
- Counters and staff invitations
- Customer QR registration and ticket tracking
- Staff queue actions
- Daily reports

IMPORTANT:
- This is a local development/portfolio MVP, not a production-ready SaaS.
- It uses SQLite and stores data in queueflow.db beside the Python file.
- Existing data from an older app.py / database is not automatically migrated.
- QR codes generated on localhost only work on the same computer/network as configured.
  To scan from public phones, deploy the app on an HTTPS domain first.
- No real SMS, WhatsApp, voice-call or OTP provider is connected.
- Do not enter real patient or other sensitive personal information.
- Before public deployment, add CSRF protection, rate limits, verified phone OTP,
  secure secret management, HTTPS, backups, audit review, privacy controls,
  production database, and security testing.
