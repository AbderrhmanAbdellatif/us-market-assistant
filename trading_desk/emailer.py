from __future__ import annotations

import smtplib
import ssl
import subprocess
from email.message import EmailMessage
from email.policy import SMTP
from email.utils import formatdate, make_msgid
from pathlib import Path
from typing import Any

from .config import PROJECT_ROOT


def _decode_response(response: bytes | str) -> str:
    if isinstance(response, bytes):
        return response.decode("utf-8", errors="replace")
    return str(response)


def decrypt_smtp_password(secret_path: Path) -> str:
    script_path = PROJECT_ROOT / "scripts" / "decrypt-secret.ps1"
    completed = subprocess.run(
        [
            "powershell.exe",
            "-NoProfile",
            "-NonInteractive",
            "-ExecutionPolicy",
            "Bypass",
            "-File",
            str(script_path),
            "-SecretPath",
            str(secret_path),
        ],
        text=True,
        encoding="utf-8",
        errors="strict",
        capture_output=True,
        timeout=20,
        check=False,
    )
    if completed.returncode != 0:
        raise RuntimeError(f"SMTP secret decryption failed: {completed.stderr[-300:]}")
    password = completed.stdout
    if not password:
        raise RuntimeError("SMTP secret decrypted to an empty value")
    return password


def send_report(
    smtp_config: dict[str, Any],
    subject: str,
    markdown_report: str,
    html_report: str,
    logger: Any,
) -> dict[str, Any]:
    secret_path = PROJECT_ROOT / smtp_config["secret_file"]
    password = decrypt_smtp_password(secret_path)
    message = EmailMessage(policy=SMTP)
    message["Subject"] = subject
    message["From"] = f'{smtp_config["from_name"]} <{smtp_config["from_address"]}>'
    message["To"] = ", ".join(smtp_config["to_addresses"])
    message["Date"] = formatdate(localtime=False)
    message["Message-ID"] = make_msgid(domain=smtp_config["from_address"].split("@")[-1])
    message.set_content(markdown_report)
    message.add_alternative(html_report, subtype="html")

    responses: list[dict[str, Any]] = []
    smtp = smtplib.SMTP(timeout=int(smtp_config["timeout_seconds"]))
    smtp._host = smtp_config["host"]
    try:
        code, response = smtp.connect(smtp_config["host"], int(smtp_config["port"]))
        responses.append({"stage": "connect", "code": code, "response": _decode_response(response)})
        code, response = smtp.ehlo()
        responses.append({"stage": "ehlo", "code": code, "response": _decode_response(response)})
        if smtp_config.get("starttls"):
            code, response = smtp.starttls(context=ssl.create_default_context())
            responses.append({"stage": "starttls", "code": code, "response": _decode_response(response)})
            code, response = smtp.ehlo()
            responses.append({"stage": "ehlo_tls", "code": code, "response": _decode_response(response)})
        code, response = smtp.login(smtp_config["username"], password)
        responses.append({"stage": "authentication", "code": code, "response": _decode_response(response)})
        code, response = smtp.mail(smtp_config["from_address"])
        responses.append({"stage": "mail_from", "code": code, "response": _decode_response(response)})
        if code not in (250, 251):
            raise RuntimeError(f"SMTP MAIL FROM rejected: {code} {_decode_response(response)}")
        for recipient in smtp_config["to_addresses"]:
            code, response = smtp.rcpt(recipient)
            responses.append(
                {"stage": "rcpt_to", "recipient": recipient, "code": code, "response": _decode_response(response)}
            )
            if code not in (250, 251):
                raise RuntimeError(f"SMTP recipient rejected: {code} {_decode_response(response)}")
        code, response = smtp.data(message.as_bytes(policy=SMTP).decode("utf-8"))
        responses.append({"stage": "data", "code": code, "response": _decode_response(response)})
        if code != 250:
            raise RuntimeError(f"SMTP message data rejected: {code} {_decode_response(response)}")
        logger.info("SMTP server accepted report for delivery: %d %s", code, _decode_response(response))
        return {
            "accepted_for_delivery": True,
            "message_id": message["Message-ID"],
            "recipients": smtp_config["to_addresses"],
            "responses": responses,
        }
    finally:
        password = ""
        try:
            code, response = smtp.quit()
            responses.append({"stage": "quit", "code": code, "response": _decode_response(response)})
        except smtplib.SMTPException:
            smtp.close()
