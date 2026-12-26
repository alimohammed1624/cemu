"""Opening the browser must not put the access code in a process argument."""
import http.client
import os
import socket
import threading
import unittest
from unittest import mock

import support  # noqa: F401  (finds lib)
from cemu_cli import browser

URL = "http://127.0.0.1:7443/SECRET"


def get(port, path):
    link = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
    link.request("GET", path)
    answer = link.getresponse()
    link.close()
    return answer.status, answer.getheader("Location")


class BrowserTest(unittest.TestCase):
    def test_only_the_right_path_gets_the_address_and_only_once(self):
        found = []
        with socket.create_server(("127.0.0.1", 0)) as server:
            port = server.getsockname()[1]
            thread = threading.Thread(target=lambda: found.append(
                browser.redirect_once(server, "/right", URL, wait=10)))
            thread.start()
            socket.create_connection(("127.0.0.1", port)).close()   # connects, asks nothing
            self.assertEqual(get(port, "/wrong"), (404, None))
            self.assertEqual(get(port, "/right"), (302, URL))
            thread.join(5)
        self.assertEqual(found, [True])
        with self.assertRaises(OSError):
            get(port, "/right")

    def test_the_code_is_not_an_argument(self):
        def popen(argv, **_):
            self.assertNotIn("SECRET", " ".join(argv))
            address = argv[1].removeprefix("http://127.0.0.1:")
            port, path = address.split("/", 1)
            threading.Thread(target=get, args=(int(port), "/" + path)).start()

        with mock.patch.object(browser.shutil, "which", return_value="/bin/xdg-open"), \
                mock.patch.dict(os.environ, {"DISPLAY": ":0"}), \
                mock.patch.object(browser.subprocess, "Popen", side_effect=popen) as started:
            self.assertTrue(browser.open_browser(URL))
        started.assert_called_once()

    def test_firefox_is_recognised(self):
        for name, answer in (("firefox.desktop", True), ("org.mozilla.firefox.desktop", True),
                             ("google-chrome.desktop", False), ("", False)):
            done = mock.Mock(stdout=name + "\n")
            with mock.patch.object(browser.subprocess, "run", return_value=done):
                self.assertEqual(browser.is_firefox(), answer, name)

    def test_gives_up(self):
        with socket.create_server(("127.0.0.1", 0)) as server:
            self.assertFalse(browser.redirect_once(server, "/x", URL, wait=0.1))


if __name__ == "__main__":
    unittest.main()
