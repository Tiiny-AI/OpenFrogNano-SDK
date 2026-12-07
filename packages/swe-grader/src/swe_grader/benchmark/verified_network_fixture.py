"""Loopback HTTP/TLS services for the Verified cases with external test inputs."""

import argparse
import base64
from email import policy
from email.parser import BytesParser
import gzip
import hashlib
import hmac
from http.cookies import SimpleCookie
from http.server import BaseHTTPRequestHandler, HTTPServer
from io import BytesIO
import json
from pathlib import Path
import re
from socketserver import ThreadingMixIn
import ssl
import subprocess
import threading
import time
from urllib.parse import parse_qsl, urlsplit


ADDRESS = "127.0.0.2"
HTTPBIN_HOSTS = ("httpbin.org", "www.httpbin.org", "eu.httpbin.org")
REQUESTS_HOSTS = HTTPBIN_HOSTS + ("www.google.co.uk",)
SPHINX_HOSTS = ("www.google.com", "www.sphinx-doc.org", "sphinx-doc.org", "www.w3.org")
REQUESTS_CASES = {"psf__requests-" + issue for issue in ("1724", "1766", "1921", "2317")}
SPHINX_CASES = {"sphinx-doc__sphinx-" + issue for issue in ("10435", "7985", "8269", "8475")}
LATEX_IMAGE_CASE = "sphinx-doc__sphinx-10435"
PYTHON_LOGO_FIXTURE = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAABAAAAAQCAIAAACQkWg2AAAAGUlEQVR4nGM0ypzGQApg"
    "Ikn1qIZRDUNKAwDXhwFRGHloFQAAAABJRU5ErkJggg=="
)


def fixture_hosts(instance):
    if instance in REQUESTS_CASES:
        return dict.fromkeys(REQUESTS_HOSTS, ADDRESS)
    if instance in SPHINX_CASES:
        return dict.fromkeys(SPHINX_HOSTS + (("www.python.org",) if instance == LATEX_IMAGE_CASE else ()), ADDRESS)
    return {}


class ThreadedHTTPServer(ThreadingMixIn, HTTPServer):
    daemon_threads = True
    allow_reuse_address = True


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt, *args):
        # Artifact logs never need request headers, authentication, or bodies.
        return

    def reply(self, status, payload=b"", headers=()):
        self.send_response(status)
        for name, value in headers:
            self.send_header(name, value)
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        print(self.command, self.headers.get("Host"), urlsplit(self.path).path, status, flush=True)
        if self.command != "HEAD":
            try:
                self.wfile.write(payload)
            except (BrokenPipeError, ConnectionResetError, ssl.SSLError):
                pass

    def json_reply(self, obj, status=200, extra_headers=()):
        body = json.dumps(obj, sort_keys=True).encode("utf-8")
        self.reply(status, body, (("Content-Type", "application/json"),) + tuple(extra_headers))

    def redirect(self, location, status=302, headers=()):
        self.reply(status, b"Redirecting to " + location.encode("utf-8"),
                   (("Location", location), ("Content-Type", "text/plain")) + tuple(headers))

    def request_data(self, parts, body):
        values = {}
        for key, value in parse_qsl(parts.query, keep_blank_values=True):
            values.setdefault(key, []).append(value)
        values = {k: v[0] if len(v) == 1 else v for k, v in values.items()}
        content_type = self.headers.get("Content-Type", "")
        text = body.decode("utf-8", "replace")
        form, files, payload = {}, {}, None
        if content_type.startswith("application/x-www-form-urlencoded"):
            form = dict(parse_qsl(text, keep_blank_values=True))
        if body and content_type.startswith("application/json"):
            try:
                payload = json.loads(text)
            except ValueError:
                pass
        if content_type.startswith("multipart/form-data"):
            mime_header = ("MIME-Version: 1.0\r\nContent-Type: " + content_type + "\r\n\r\n").encode("ascii")
            message = BytesParser(policy=policy.default).parsebytes(mime_header + body)
            if message.is_multipart():
                for part in message.iter_parts():
                    key = part.get_param("name", header="content-disposition")
                    if key:
                        part_data = part.get_payload(decode=True).decode("utf-8", "replace")
                        (files if part.get_filename() is not None else form)[key] = part_data
        scheme = "https" if isinstance(self.connection, ssl.SSLSocket) else "http"
        return dict(args=values, data=text, files=files, form=form,
                    headers=dict(self.headers.items()), json=payload,
                    origin=self.client_address[0],
                    url=scheme + "://" + self.headers.get("Host", "httpbin.org") + self.path)

    def digest(self, parts, segments):
        _, qop, user, password = segments[:4]
        realm, nonce = "httpbin", "429a875798e949ae85dccebd3bd45f35"
        auth = self.headers.get("Authorization", "")
        fields = dict((key, quoted or plain) for key, quoted, plain in re.findall(
            r'([A-Za-z0-9_]+)=(?:"([^"]*)"|([^,\s]+))', auth))

        def md5(value):
            return hashlib.md5(value.encode("utf-8")).hexdigest()

        ha1 = md5(":".join((user, realm, password)))
        ha2 = md5(":".join((self.command, fields.get("uri", ""))))
        request_target = parts.path + (("?" + parts.query) if parts.query else "")
        expected = md5(":".join((ha1, nonce, fields.get("nc", ""), fields.get("cnonce", ""), qop, ha2)))
        if (auth.startswith("Digest ") and fields.get("username") == user and fields.get("nonce") == nonce
                and fields.get("realm") == realm and fields.get("uri") == request_target
                and hmac.compare_digest(expected, fields.get("response", ""))):
            self.json_reply({"authenticated": True, "user": user})
            return
        challenge = 'Digest realm="{}", nonce="{}", algorithm=MD5, qop="{}"'.format(realm, nonce, qop)
        self.reply(401, headers=(("WWW-Authenticate", challenge), ("Set-Cookie", "fake=fake_value; Path=/")))

    def handle_httpbin(self, parts, body):
        path = parts.path
        segments = path.strip("/").split("/")
        route = segments[0]
        query = parse_qsl(parts.query, keep_blank_values=True)
        if route in ("get", "post", "put", "patch", "delete", "anything", "head"):
            self.json_reply(self.request_data(parts, body))
        elif route == "headers":
            self.json_reply({"headers": dict(self.headers.items())})
        elif route == "user-agent":
            self.json_reply({"user-agent": self.headers.get("User-Agent", "")})
        elif route == "ip":
            self.json_reply({"origin": self.client_address[0]})
        elif route == "cookies" and segments[1:] == ["set"]:
            self.redirect("/cookies", headers=tuple(("Set-Cookie", k + "=" + v + "; Path=/") for k, v in query))
        elif route == "cookies":
            cookies = SimpleCookie(self.headers.get("Cookie", ""))
            self.json_reply({"cookies": {k: v.value for k, v in cookies.items()}})
        elif route == "response-headers":
            self.json_reply(dict(query), extra_headers=query)
        elif route == "basic-auth" and len(segments) == 3:
            _, user, password = segments
            target = "Basic " + base64.b64encode((user + ":" + password).encode()).decode("ascii")
            if self.headers.get("Authorization") == target:
                self.json_reply({"authenticated": True, "user": user})
            else:
                self.reply(401, headers=(("WWW-Authenticate", 'Basic realm="httpbin"'),))
        elif route == "digest-auth" and len(segments) >= 4:
            self.digest(parts, segments)
        elif route in ("redirect", "relative-redirect", "absolute-redirect") and len(segments) == 2:
            left = int(segments[1]) - 1
            location = ("/" + route + "/" + str(left)) if left > 0 else "/get"
            if route == "absolute-redirect":
                scheme = "https" if isinstance(self.connection, ssl.SSLSocket) else "http"
                location = scheme + "://" + self.headers.get("Host", "httpbin.org") + location
            self.redirect(location)
        elif route == "redirect-to":
            options = dict(query)
            self.redirect(options["url"], int(options.get("status_code", "302")))
        elif route == "status" and len(segments) == 2:
            status = int(segments[1])
            if status in (301, 302, 303, 305, 307, 308):
                self.redirect("/redirect/1", status)
            else:
                self.reply(status)
        elif route == "delay" and len(segments) == 2:
            time.sleep(min(10, float(segments[1])))
            self.json_reply(self.request_data(parts, body))
        elif route == "gzip":
            body_out = BytesIO()
            with gzip.GzipFile(fileobj=body_out, mode="wb", mtime=0) as zipped:
                zipped.write(json.dumps({"gzipped": True, "headers": dict(self.headers.items())}).encode())
            self.reply(200, body_out.getvalue(),
                       (("Content-Type", "application/json"), ("Content-Encoding", "gzip")))
        elif route == "html":
            self.reply(200, b"<html><body><h1>Herman Melville - Moby-Dick</h1></body></html>",
                       (("Content-Type", "text/html; charset=utf-8"),))
        elif route == "encoding" and segments[1:] == ["utf8"]:
            self.reply(200, "UTF-8: café".encode("utf-8"), (("Content-Type", "text/plain; charset=utf-8"),))
        elif route == "":
            self.redirect("/get")
        else:
            self.reply(404)

    def service(self):
        try:
            length = int(self.headers.get("Content-Length", "0"))
            if length < 0 or length > 2 * 1024 * 1024:
                self.reply(413)
                return
            body = self.rfile.read(length) if length else b""
            host = self.headers.get("Host", "").split(":", 1)[0].lower()
            parts = urlsplit(self.path)
            if host in HTTPBIN_HOSTS:
                self.handle_httpbin(parts, body)
                return
            if host == "www.python.org" and parts.path == "/static/img/python-logo.png":
                self.reply(200, PYTHON_LOGO_FIXTURE, (("Content-Type", "image/png"),))
                return
            if host in ("www.google.com", "www.google.co.uk") and parts.path in ("", "/"):
                content = b"<html><body><h1>Search</h1></body></html>"
            elif host in ("www.sphinx-doc.org", "sphinx-doc.org") and re.fullmatch(
                    r"/en/[^/]+/(intro|tutorial|usage/installation)\.html", parts.path):
                content = b'<html><body><h1 id="install-sphinx">Installing Sphinx</h1></body></html>'
            elif host == "www.w3.org" and parts.path == "/TR/2006/REC-xml-names-20060816/":
                content = b'<html><body><h1 id="defaulting">Namespace Defaulting</h1></body></html>'
            else:
                self.reply(404)
                return
            self.reply(200, content, (("Content-Type", "text/html; charset=utf-8"),))
        except (BrokenPipeError, ConnectionResetError, ssl.SSLError):
            pass
        except (KeyError, ValueError):
            self.reply(400)

    do_GET = do_HEAD = do_POST = do_PUT = do_PATCH = do_DELETE = service


def prepare_tls(root, domains):
    text = """[req]
prompt=no
distinguished_name=dn
[dn]
CN=Verified isolated test CA
[ca]
basicConstraints=critical,CA:TRUE
keyUsage=critical,keyCertSign,cRLSign
subjectKeyIdentifier=hash
[server]
basicConstraints=critical,CA:FALSE
keyUsage=critical,digitalSignature,keyEncipherment
extendedKeyUsage=serverAuth
subjectAltName={}
""".format(",".join("DNS:" + name for name in domains))
    (root / "openssl.cnf").write_text(text)

    def openssl(*args):
        subprocess.run(("openssl",) + args, cwd=str(root), check=True,
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

    openssl("req", "-x509", "-newkey", "rsa:2048", "-nodes", "-sha256", "-days", "2",
            "-config", "openssl.cnf", "-extensions", "ca", "-keyout", "ca.key", "-out", "ca.pem")
    openssl("req", "-newkey", "rsa:2048", "-nodes", "-sha256", "-config", "openssl.cnf",
            "-subj", "/CN=" + domains[0], "-keyout", "server.key", "-out", "server.csr")
    openssl("x509", "-req", "-in", "server.csr", "-CA", "ca.pem", "-CAkey", "ca.key",
            "-set_serial", "1", "-days", "2", "-sha256", "-extfile", "openssl.cnf",
            "-extensions", "server", "-out", "server.pem")
    (root / "ca.key").unlink()


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("directory", type=Path)
    parser.add_argument("hosts", nargs="+")
    args = parser.parse_args()
    root = args.directory
    prepare_tls(root, args.hosts)
    http = ThreadedHTTPServer((ADDRESS, 80), Handler)
    https = ThreadedHTTPServer((ADDRESS, 443), Handler)
    context = ssl.SSLContext(getattr(ssl, "PROTOCOL_TLS_SERVER", ssl.PROTOCOL_TLSv1_2))
    context.load_cert_chain(str(root / "server.pem"), str(root / "server.key"))
    https.socket = context.wrap_socket(https.socket, server_side=True)
    thread = threading.Thread(target=http.serve_forever)
    thread.daemon = True
    thread.start()
    (root / "ready").touch()
    https.serve_forever()


if __name__ == "__main__":
    main()
