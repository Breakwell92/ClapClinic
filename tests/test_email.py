"""Offline tests for notify_email(): TLS on port 465, STARTTLS only when the
server offers it, and never a password sent in the clear unless asked."""
import contextlib
import io
import json
import os
import smtplib
import socket
import sys
import threading
import unittest
from unittest import mock

# Lets this file run by its dotted name too (python3 -m unittest
# tests.test_email), not only through discover -s tests.
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from helpers import ClapClinicTestCase, load_clap_clinic


class FakeSMTP:
    """Records the calls notify_email() makes. offers_starttls says whether
    EHLO lists STARTTLS."""

    offers_starttls = True
    instances = []

    def __init__(self, host, port, timeout=None):
        self.host, self.port, self.timeout = host, port, timeout
        self.calls = []
        FakeSMTP.instances.append(self)
        if port == 465 and type(self) is FakeSMTP:
            # Like real smtplib: plain SMTP to an implicit-TLS port gets no
            # greeting, so the constructor times out.
            raise smtplib.SMTPServerDisconnected("timed out waiting for the greeting")

    def __enter__(self):
        return self

    def __exit__(self, *args):
        self.calls.append("quit")
        return False

    def ehlo(self):
        self.calls.append("ehlo")

    def ehlo_or_helo_if_needed(self):
        self.calls.append("ehlo")

    def has_extn(self, name):
        if "ehlo" not in self.calls:
            raise AssertionError("has_extn before ehlo")
        return name.lower() == "starttls" and self.offers_starttls

    def starttls(self):
        self.calls.append("starttls")

    def login(self, user, password):
        self.calls.append(("login", user, password))

    def send_message(self, msg):
        self.calls.append(("send", msg["To"], msg["Subject"]))


class FakeSMTPSSL(FakeSMTP):
    pass


class EmailTestCase(ClapClinicTestCase):
    env = {"SMTP_HOST": "mail.example.invalid", "EMAIL_TO": "team@example.invalid",
           "EMAIL_FROM": "clap@example.invalid"}

    def setUp(self):
        super().setUp()
        FakeSMTP.instances = []
        FakeSMTP.offers_starttls = True

    def send(self, offers_starttls=True, **settings):
        # Loaded again, as a run with these settings would be.
        self.cc = load_clap_clinic(self, {**self.env, **settings})
        FakeSMTP.offers_starttls = offers_starttls
        with mock.patch.object(self.cc.smtplib, "SMTP", FakeSMTP), \
                mock.patch.object(self.cc.smtplib, "SMTP_SSL", FakeSMTPSSL):
            self.cc.notify_email("Clap Clinic: 1 new advisory", "body", {})
        [server] = FakeSMTP.instances
        return server

    def sent(self, server):
        return [c for c in server.calls if isinstance(c, tuple) and c[0] == "send"]


class StartTlsTest(EmailTestCase):
    def test_starttls_is_used_when_offered(self):
        server = self.send(SMTP_USERNAME="user", SMTP_PASSWORD="secret")
        self.assertIs(type(server), FakeSMTP)
        self.assertEqual((server.host, server.port), ("mail.example.invalid", 587))
        self.assertEqual(server.calls[:2], ["ehlo", "starttls"])
        # The login comes after STARTTLS, so the password is encrypted.
        self.assertEqual(server.calls[2], ("login", "user", "secret"))
        self.assertEqual(len(self.sent(server)), 1)

    def test_starttls_is_skipped_when_not_offered(self):
        server = self.send(offers_starttls=False, SMTP_PORT="25")
        self.assertEqual(server.port, 25)
        self.assertNotIn("starttls", server.calls)
        self.assertEqual(self.sent(server),
                         [("send", "team@example.invalid", "Clap Clinic: 1 new advisory")])

    def test_password_is_not_sent_in_the_clear(self):
        # A server (or someone in the way) that hides STARTTLS must not get
        # the password.
        with self.assertRaisesRegex(RuntimeError, "does not offer STARTTLS"):
            self.send(offers_starttls=False, SMTP_USERNAME="user", SMTP_PASSWORD="secret")
        [server] = FakeSMTP.instances
        self.assertFalse(any(isinstance(c, tuple) and c[0] == "login" for c in server.calls))
        self.assertEqual(self.sent(server), [])
        self.assertIn("quit", server.calls)

    def test_none_skips_tls_even_when_offered(self):
        server = self.send(SMTP_TLS="none", SMTP_USERNAME="user", SMTP_PASSWORD="secret")
        self.assertIs(type(server), FakeSMTP)
        self.assertNotIn("starttls", server.calls)
        self.assertIn(("login", "user", "secret"), server.calls)
        self.assertEqual(len(self.sent(server)), 1)

    def test_none_uses_plain_smtp_on_port_465_too(self):
        # The warning must come out before the connection, which times out.
        out = io.StringIO()
        with contextlib.redirect_stdout(out), \
                self.assertRaises(smtplib.SMTPServerDisconnected):
            self.send(SMTP_TLS="none", SMTP_PORT="465")
        [server] = FakeSMTP.instances
        self.assertIs(type(server), FakeSMTP)
        self.assertEqual(server.port, 465)
        self.assertIn("::warning::smtp-tls is none but smtp-port is 465", out.getvalue())

    def test_bad_value_still_uses_tls(self):
        # Falls back to auto, so a typo never turns TLS off.
        server = self.send(SMTP_TLS="yes", SMTP_USERNAME="user", SMTP_PASSWORD="secret")
        self.assertEqual(server.calls[:2], ["ehlo", "starttls"])
        self.assertEqual(server.calls[2], ("login", "user", "secret"))


class ImplicitTlsTest(EmailTestCase):
    def test_port_465_uses_smtp_ssl(self):
        server = self.send(SMTP_PORT="465", SMTP_USERNAME="user", SMTP_PASSWORD="secret")
        self.assertIs(type(server), FakeSMTPSSL)
        self.assertEqual(server.port, 465)
        self.assertNotIn("starttls", server.calls)
        self.assertIn(("login", "user", "secret"), server.calls)
        self.assertEqual(len(self.sent(server)), 1)


class HeloOnlyRelay:
    """A minimal SMTP server on 127.0.0.1 that answers EHLO with 502, as an
    old relay does, and records the commands it gets."""

    def __init__(self):
        self.sock = socket.socket()
        self.sock.bind(("127.0.0.1", 0))
        self.sock.listen(1)
        self.port = self.sock.getsockname()[1]
        self.commands = []
        self.thread = threading.Thread(target=self.serve, daemon=True)
        self.thread.start()

    def serve(self):
        conn, _ = self.sock.accept()
        with conn, conn.makefile("rb") as rfile:
            def reply(text):
                conn.sendall(text.encode() + b"\r\n")
            reply("220 relay ready")
            in_data = False
            for raw in rfile:
                line = raw.decode().rstrip("\r\n")
                if in_data:
                    if line == ".":
                        in_data = False
                        reply("250 queued")
                    continue
                verb = line.split(" ", 1)[0].upper()
                self.commands.append(verb)
                if verb == "EHLO":
                    reply("502 command not implemented")
                elif verb == "DATA":
                    in_data = True
                    reply("354 go ahead")
                elif verb == "QUIT":
                    reply("221 bye")
                    return
                else:
                    reply("250 ok")

    def close(self):
        self.sock.close()
        self.thread.join(5)


class RealSmtplibTest(ClapClinicTestCase):
    def test_helo_only_relay_gets_the_mail(self):
        relay = HeloOnlyRelay()
        self.addCleanup(relay.close)
        cc = load_clap_clinic(self, {
            **EmailTestCase.env, "SMTP_HOST": "127.0.0.1", "SMTP_PORT": str(relay.port),
        })
        cc.notify_email("Clap Clinic: 1 new advisory", "body", {})
        relay.thread.join(5)
        self.assertEqual(relay.commands[:2], ["EHLO", "HELO"])
        self.assertIn("DATA", relay.commands)
        self.assertNotIn("STARTTLS", relay.commands)


class SmtpTlsSettingTest(ClapClinicTestCase):
    def test_bad_value_is_reported_by_main_and_fails_the_run(self):
        out = io.StringIO()
        cc = load_clap_clinic(self, {"SMTP_TLS": "yes", "SCAN_FILE": "missing.json",
                                     "GITHUB_OUTPUT": os.path.join(self.tmpdir, "out")})
        with contextlib.redirect_stdout(out):
            self.assertEqual(cc.main(), 1)
        self.assertIn("::error::smtp-tls must be 'auto' or 'none', not 'yes'", out.getvalue())

    def setting(self, value):
        cc = load_clap_clinic(self, {"SMTP_TLS": value})
        return cc.SMTP_TLS, cc.CONFIG_ERRORS

    def test_values(self):
        self.assertEqual(self.setting("")[0], "auto")
        self.assertEqual(self.setting(" NONE ")[0], "none")
        self.assertEqual(self.setting("Auto"), ("auto", []))

    def test_bad_value_is_a_config_error_and_falls_back_to_auto(self):
        value, errors = self.setting("starttls")
        self.assertEqual(value, "auto")
        self.assertEqual(len(errors), 1)
        self.assertIn("smtp-tls must be 'auto' or 'none'", errors[0])

    def test_config_file_cannot_turn_tls_off(self):
        # It decides whether the password is encrypted, so like credentials
        # it is input only.
        config = os.path.join(self.tmpdir, "clap-clinic.json")
        with open(config, "w") as f:
            json.dump({"smtp-tls": "none"}, f)
        with contextlib.redirect_stdout(io.StringIO()):
            cc = load_clap_clinic(self, {"CONFIG_FILE": config})
        self.assertEqual(cc.SMTP_TLS, "auto")
        self.assertEqual(len(cc.CONFIG_ERRORS), 1)
        self.assertIn("'smtp-tls' cannot be set in the config file", cc.CONFIG_ERRORS[0])


if __name__ == "__main__":
    unittest.main()
