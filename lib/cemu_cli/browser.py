"""Open an address in the browser without showing its access code to others.

Every user of a computer can read the arguments of every program, so the address
itself must not be one. The browser gets a one-time local address instead, which
answers once with a redirect to the real one.
"""
import os
import secrets
import shutil
import socket
import subprocess
import time

WAIT = 20       # seconds for the browser to start and ask


def open_browser(url):
    """True when a browser has asked for the address."""
    opener = shutil.which("xdg-open")
    if not opener or not (os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY")):
        return False
    path = "/" + secrets.token_urlsafe(24)
    with socket.create_server(("127.0.0.1", 0)) as server:
        try:
            subprocess.Popen([opener, f"http://127.0.0.1:{server.getsockname()[1]}{path}"],
                             stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                             stderr=subprocess.DEVNULL, start_new_session=True)
        except OSError:
            return False
        return redirect_once(server, path, url)


def is_firefox():
    """Whether the default browser is Firefox, as far as the desktop says."""
    try:
        done = subprocess.run(["xdg-settings", "get", "default-web-browser"], timeout=5,
                              capture_output=True, text=True)
    except (OSError, subprocess.TimeoutExpired):
        return False
    return "firefox" in done.stdout.lower()


def redirect_once(server, path, url, wait=WAIT):
    end = time.monotonic() + wait
    while (left := end - time.monotonic()) > 0:
        server.settimeout(left)
        try:
            client, _ = server.accept()
        except OSError:
            return False
        with client:
            try:
                if asked_for(client) == path:
                    client.sendall(f"HTTP/1.1 302 Found\r\nLocation: {url}\r\n"
                                   "Cache-Control: no-store\r\nReferrer-Policy: no-referrer\r\n"
                                   "Content-Length: 0\r\nConnection: close\r\n\r\n".encode())
                    return True
                client.sendall(b"HTTP/1.1 404 Not Found\r\nContent-Length: 0\r\n"
                               b"Connection: close\r\n\r\n")
            except OSError:
                pass        # a browser may open a connection and not use it
    return False


def asked_for(client):
    """The path of a GET request, or None."""
    client.settimeout(1)
    data = b""
    while b"\r\n\r\n" not in data and len(data) < 65536:
        more = client.recv(4096)
        if not more:
            break
        data += more
    words = data.split(b"\r\n", 1)[0].decode("latin-1").split(" ")
    return words[1] if len(words) == 3 and words[0] == "GET" else None
