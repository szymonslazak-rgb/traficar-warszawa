import base64
import json
import re
import shutil
import subprocess
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest import mock

import protect
import report

NOW = datetime(2026, 11, 23, 12, 0, tzinfo=timezone.utc)
SECRET_PAGE = "<html><body>RENAULT Clio V 12345 zamówień</body></html>"


def payload(page: str) -> dict:
    return json.loads(re.search(r'<script id="payload" type="application/json">(.*?)</script>', page, re.S).group(1))


def decrypt(page: str, password: str) -> str:
    from cryptography.hazmat.primitives import hashes
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM
    from cryptography.hazmat.primitives.kdf.pbkdf2 import PBKDF2HMAC

    p = payload(page)
    key = PBKDF2HMAC(algorithm=hashes.SHA256(), length=32, salt=base64.b64decode(p["s"]), iterations=p["n"]).derive(
        password.encode("utf-8")
    )
    return AESGCM(key).decrypt(base64.b64decode(p["i"]), base64.b64decode(p["c"]), None).decode("utf-8")


class ProtectTest(unittest.TestCase):
    def test_right_password_gives_the_page_back(self):
        page = protect.encrypt_page(SECRET_PAGE, "kon-zielony-parasol-77")
        self.assertEqual(decrypt(page, "kon-zielony-parasol-77"), SECRET_PAGE)

    def test_wrong_password_does_not(self):
        page = protect.encrypt_page(SECRET_PAGE, "kon-zielony-parasol-77")
        with self.assertRaises(Exception):
            decrypt(page, "zle-haslo")

    def test_nothing_readable_is_left_in_the_public_file(self):
        page = protect.encrypt_page(SECRET_PAGE, "kon-zielony-parasol-77")
        self.assertNotIn("Clio", page)
        self.assertIn('name="robots" content="noindex', page)

    def test_every_page_gets_fresh_salt_and_iv(self):
        a = payload(protect.encrypt_page(SECRET_PAGE, "x"))
        b = payload(protect.encrypt_page(SECRET_PAGE, "x"))
        self.assertNotEqual(a["s"], b["s"])
        self.assertNotEqual(a["i"], b["i"])

    def test_empty_password_is_refused(self):
        with self.assertRaises(ValueError):
            protect.encrypt_page(SECRET_PAGE, "")

    def test_language_changes_the_prompt(self):
        self.assertIn("Odblokuj", protect.encrypt_page(SECRET_PAGE, "x", "pl"))
        self.assertIn("Unlock", protect.encrypt_page(SECRET_PAGE, "x", "en"))

    def test_browser_code_opens_what_python_sealed(self):
        page = protect.encrypt_page(SECRET_PAGE, "kon-zielony-parasol-77")
        code = re.search(r"// BEGIN decrypt\n(.*?)// END decrypt", page, re.S).group(1)
        script = code + f"\nconst P = {json.dumps(payload(page))};\n" + (
            "(async () => {"
            "console.log(await decryptPayload('kon-zielony-parasol-77', P));"
            "try { await decryptPayload('zle', P); console.log('OPENED'); } catch (e) { console.log('REFUSED'); }"
            "})();"
        )
        try:
            result = subprocess.run(["node", "-e", script], capture_output=True, text=True, timeout=60)
        except FileNotFoundError:
            self.skipTest("node is not installed")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.split("\n")[:2], [SECRET_PAGE, "REFUSED"])


class WriteReportTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp)
        (self.tmp / "data").mkdir()

    def test_password_encrypts_both_languages(self):
        out = self.tmp / "docs" / "index.html"
        with mock.patch.object(report, "render", side_effect=lambda data, lang="pl": f"<p>tajne {lang}</p>"):
            report.write_report(self.tmp / "data", out, {}, NOW, "haslo-testowe")
        for relative, lang in (("index.html", "pl"), ("en/index.html", "en")):
            page = (out.parent / relative).read_text("utf-8")
            self.assertNotIn("tajne", page)
            self.assertEqual(decrypt(page, "haslo-testowe"), f"<p>tajne {lang}</p>")

    def test_without_password_pages_stay_plain(self):
        out = self.tmp / "docs" / "index.html"
        report.write_report(self.tmp / "data", out, {}, NOW)
        self.assertIn("<!doctype html>", out.read_text("utf-8"))


if __name__ == "__main__":
    unittest.main()
