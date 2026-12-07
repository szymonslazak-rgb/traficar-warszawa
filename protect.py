"""Wraps a finished report page in a password prompt.

The page itself is encrypted with AES-256-GCM, the key derived from the password with PBKDF2.
What goes on the public site is a small login page plus the encrypted bytes: without the
password there is nothing readable in it. The browser decrypts the page locally with WebCrypto
and remembers the password for 24 hours from the moment it was typed, so the automatic reload
does not ask again. After 24 hours the password is requested once more.
"""

from __future__ import annotations

import base64
import json
import os

ITERATIONS = 600_000

TEXTS = {
    "pl": {
        "title": "Traficar: dostęp chroniony hasłem",
        "heading": "Dostęp chroniony hasłem",
        "hint": "Podaj hasło, żeby zobaczyć raport.",
        "label": "Hasło",
        "button": "Odblokuj",
        "wrong": "Nieprawidłowe hasło.",
        "busy": "Odszyfrowuję…",
    },
    "en": {
        "title": "Traficar: password protected",
        "heading": "Password protected",
        "hint": "Enter the password to see the report.",
        "label": "Password",
        "button": "Unlock",
        "wrong": "Wrong password.",
        "busy": "Decrypting…",
    },
}

PAGE = """<!doctype html>
<html lang="__LANG__">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta name="robots" content="noindex, nofollow">
<title>__TITLE__</title>
<style>
:root { --bg: #f6f6f8; --card: #fff; --fg: #17171c; --muted: #61616d; --line: #e3e3ea; --accent: #5b21b6; --accent-fg: #fff; --warn: #b42318; }
@media (prefers-color-scheme: dark) {
  :root { --bg: #121216; --card: #1b1b21; --fg: #eeeef3; --muted: #9c9cab; --line: #2c2c36; --accent: #8b5cf6; --warn: #f97066; }
}
* { box-sizing: border-box; }
body { margin: 0; min-height: 100vh; display: flex; align-items: center; justify-content: center; padding: 16px; background: var(--bg); color: var(--fg); font: 15px/1.5 system-ui, -apple-system, "Segoe UI", sans-serif; }
form { width: 100%; max-width: 360px; background: var(--card); border: 1px solid var(--line); border-radius: 16px; padding: 24px; display: flex; flex-direction: column; gap: 12px; }
h1 { margin: 0; font-size: 20px; }
p { margin: 0; color: var(--muted); }
label { font-size: 12px; font-weight: 600; letter-spacing: 0.02em; text-transform: uppercase; color: var(--muted); }
input { font: inherit; height: 42px; border: 1px solid var(--line); border-radius: 10px; padding: 0 12px; background: var(--bg); color: var(--fg); }
input:focus { outline: 2px solid var(--accent); outline-offset: 0; }
button { font: inherit; height: 42px; border: 0; border-radius: 10px; background: var(--accent); color: var(--accent-fg); font-weight: 600; cursor: pointer; }
button:disabled { opacity: 0.6; cursor: default; }
#msg { min-height: 20px; font-size: 13px; color: var(--warn); }
</style>
</head>
<body>
<form id="form">
  <h1>__HEADING__</h1>
  <p>__HINT__</p>
  <label for="pw">__LABEL__</label>
  <input id="pw" type="password" autocomplete="current-password" autofocus required>
  <button id="go" type="submit">__BUTTON__</button>
  <div id="msg" role="alert"></div>
</form>
<script id="payload" type="application/json">__PAYLOAD__</script>
<script>
(function () {
  var TEXT = __TEXT__;
  var KEY = "traficar-access";
  var TTL = 24 * 60 * 60 * 1000;
  var P = JSON.parse(document.getElementById("payload").textContent);
  var form = document.getElementById("form"), pw = document.getElementById("pw");
  var go = document.getElementById("go"), msg = document.getElementById("msg");

  // BEGIN decrypt
  function fromBase64(text) {
    var raw = atob(text), bytes = new Uint8Array(raw.length);
    for (var i = 0; i < raw.length; i++) bytes[i] = raw.charCodeAt(i);
    return bytes;
  }
  async function decryptPayload(password, p) {
    var base = await crypto.subtle.importKey("raw", new TextEncoder().encode(password), "PBKDF2", false, ["deriveKey"]);
    var key = await crypto.subtle.deriveKey(
      { name: "PBKDF2", salt: fromBase64(p.s), iterations: p.n, hash: "SHA-256" },
      base, { name: "AES-GCM", length: 256 }, false, ["decrypt"]);
    var plain = await crypto.subtle.decrypt({ name: "AES-GCM", iv: fromBase64(p.i) }, key, fromBase64(p.c));
    return new TextDecoder().decode(plain);
  }
  // END decrypt

  function remember(password, since) {
    try { localStorage.setItem(KEY, JSON.stringify({ p: password, t: since })); } catch (e) {}
  }
  function forget() {
    try { localStorage.removeItem(KEY); } catch (e) {}
  }
  function saved() {
    try {
      var s = JSON.parse(localStorage.getItem(KEY) || "null");
      if (!s) return null;
      if (Date.now() - s.t >= TTL) { forget(); return null; }
      return s;
    } catch (e) { return null; }
  }
  async function unlock(password, since) {
    var html;
    try { html = await decryptPayload(password, P); } catch (e) { return false; }
    remember(password, since);
    document.open();
    document.write(html);
    document.close();
    return true;
  }

  form.addEventListener("submit", async function (e) {
    e.preventDefault();
    go.disabled = true;
    msg.textContent = TEXT.busy;
    var ok = await unlock(pw.value, Date.now());
    if (!ok) {
      msg.textContent = TEXT.wrong;
      go.disabled = false;
      pw.select();
    }
  });

  var stored = saved();
  if (stored) unlock(stored.p, stored.t).then(function (ok) { if (!ok) forget(); });
})();
</script>
</body>
</html>
"""


def _b64(data: bytes) -> str:
    return base64.b64encode(data).decode("ascii")


def encrypt_page(html: str, password: str, lang: str = "pl") -> str:
    """The login page that holds `html` encrypted with `password`."""
    if not password:
        raise ValueError("puste haslo")
    try:
        from cryptography.hazmat.primitives import hashes
        from cryptography.hazmat.primitives.ciphers.aead import AESGCM
        from cryptography.hazmat.primitives.kdf.pbkdf2 import PBKDF2HMAC
    except ImportError as error:
        raise RuntimeError("brak biblioteki cryptography (pip install cryptography)") from error

    salt, iv = os.urandom(16), os.urandom(12)
    key = PBKDF2HMAC(algorithm=hashes.SHA256(), length=32, salt=salt, iterations=ITERATIONS).derive(
        password.encode("utf-8")
    )
    sealed = AESGCM(key).encrypt(iv, html.encode("utf-8"), None)
    payload = {"s": _b64(salt), "i": _b64(iv), "c": _b64(sealed), "n": ITERATIONS}

    text = TEXTS["en" if lang == "en" else "pl"]
    page = PAGE.replace("__LANG__", "en" if lang == "en" else "pl")
    page = page.replace("__TITLE__", text["title"]).replace("__HEADING__", text["heading"])
    page = page.replace("__HINT__", text["hint"]).replace("__LABEL__", text["label"])
    page = page.replace("__BUTTON__", text["button"])
    page = page.replace("__TEXT__", json.dumps(text, ensure_ascii=False))
    return page.replace("__PAYLOAD__", json.dumps(payload, separators=(",", ":")))
