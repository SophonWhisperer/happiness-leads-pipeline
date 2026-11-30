"""HTTPS that works on a Mac.

Python from python.org on macOS ships without trusted root certificates,
so every https call fails with CERTIFICATE_VERIFY_FAILED. Use certifi if it
is installed, else the Mac's own certificate file, else Python's default.
"""
import os, ssl, urllib.request

_CTX = None


def context():
    global _CTX
    if _CTX is None and os.environ.get("SSL_CERT_FILE"):
        _CTX = ssl.create_default_context()
    if _CTX is None:
        try:
            import certifi
            _CTX = ssl.create_default_context(cafile=certifi.where())
        except Exception:
            for f in ("/etc/ssl/cert.pem", "/usr/local/etc/openssl/cert.pem",
                      "/opt/homebrew/etc/openssl@3/cert.pem"):
                if os.path.exists(f):
                    _CTX = ssl.create_default_context(cafile=f)
                    break
            else:
                _CTX = ssl.create_default_context()
    return _CTX


def urlopen(req, timeout=30):
    return urllib.request.urlopen(req, timeout=timeout, context=context())
