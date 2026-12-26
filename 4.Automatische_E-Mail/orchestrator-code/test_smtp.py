import os
import smtplib
import ssl
from email.message import EmailMessage
from dotenv import load_dotenv

load_dotenv()

SMTP_HOST = "smtp.gmail.com"
SMTP_PORT = 587
SMTP_USER = os.environ["SMTP_USER"]
SMTP_PASSWORD = os.environ["SMTP_PASSWORD"]

msg = EmailMessage()
msg["Subject"] = "Testmail orchestrator"
msg["From"] = SMTP_USER
msg["To"] = "student@student.vives.be"
msg.set_content("Dit is een testmail vanuit het orchestrator-prototype.")

context = ssl.create_default_context()
with smtplib.SMTP(SMTP_HOST, SMTP_PORT) as server:
    server.starttls(context=context)
    server.login(SMTP_USER, SMTP_PASSWORD)
    server.send_message(msg)

print("Verzonden!")