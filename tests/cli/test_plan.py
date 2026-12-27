import csv
import json
import os
import socket
import tempfile
import unittest

import support  # noqa: F401
from cemu_cli import CemuError
from cemu_cli.plan import (Plan, check_cpus, check_listen, check_memory, check_resolution,
                           check_share, clean_name, pick_port, port_is_free, share_danger)


def after(args, option):
    return [args[i + 1] for i, a in enumerate(args) if a == option]


class PlanTest(unittest.TestCase):
    def plan(self, **more):
        return Plan(**{"name": "work", "image": "localhost/cemu:arch", "port": 7450, **more})

    def test_rootless_podman(self):
        args = self.plan(devices=["/dev/dri/renderD129"], keep_groups=True).create_args()
        self.assertIn("--userns=keep-id:uid=1000,gid=1000", args)
        self.assertEqual(after(args, "--user"), ["0"])
        self.assertEqual(after(args, "--publish"),
                         ["127.0.0.1:7450:7443/tcp", "127.0.0.1:7450:7443/udp"])
        self.assertEqual(after(args, "--device"), ["/dev/dri/renderD129"])
        self.assertEqual(after(args, "--group-add"), ["keep-groups"])
        self.assertEqual(args[-1], "localhost/cemu:arch")

    def test_docker(self):
        args = self.plan(engine="docker", rootless=False, gids=[987]).create_args()
        self.assertFalse([a for a in args if "userns" in a])
        self.assertEqual(after(args, "--group-add"), ["987"])

    def test_never_privileged(self):
        for engine in ("podman", "docker"):
            plan = self.plan(engine=engine, share="/srv/x", devices=["nvidia.com/gpu=all"])
            self.assertNotIn("privileged", " ".join(plan.create_args()) + plan.compose())

    def test_nothing_published_without_a_port(self):
        self.assertNotIn("--publish", self.plan(port=None).create_args())

    def test_ipv6(self):
        args = self.plan(listen="::1").create_args()
        self.assertTrue(after(args, "--publish")[0].startswith("[::1]:7450:"))

    def test_share_with_odd_name_stays_one_value(self):
        folder = "/srv/a,b:c d"
        value = after(self.plan(share=folder, share_read_only=True).create_args(), "--mount")[1]
        self.assertEqual(next(csv.reader([value])),
                         ["type=bind", f"source={folder}", "target=/shared", "readonly=true"])

    def test_label_round_trip(self):
        plan = self.plan(env={"GPU": "auto"}, share="/srv/ü")
        self.assertEqual(Plan.from_label(plan.to_label()), plan)
        newer = json.dumps({**json.loads(plan.to_label()), "from_the_future": 1})
        self.assertEqual(Plan.from_label(newer), plan)
        for bad in ("", "[]", "{}", "nonsense"):
            self.assertIsNone(Plan.from_label(bad))

    def test_compose(self):
        text = self.plan(env={"GPU": "on"}, share="/srv/$x", cpus="2", memory="4g",
                         devices=["/dev/dri/renderD128"]).compose()
        for part in ('userns_mode: "keep-id:uid=1000,gid=1000"', '- "127.0.0.1:7450:7443/udp"',
                     'source: "/srv/$$x"', '- "/dev/dri/renderD128:/dev/dri/renderD128"',
                     'name: "cemu-work-home"', "cpus: 2", 'mem_limit: "4g"'):
            self.assertIn(part, text)

    def test_compose_service_names_are_strings(self):
        for name in ("123", "true", "null", "1e3"):
            with self.subTest(name=name):
                text = self.plan(name=name).compose()
                self.assertIn(f'services:\n  "{name}":\n', text)

    def test_names(self):
        for good in ("a", "work", "my-desktop", "x86", "a" * 40):
            self.assertEqual(clean_name(good), good)
        self.assertEqual(clean_name("cemu-work"), "work")
        for bad in ("", "-a", "a-", "A", "a b", "a_b", "a/b", "../x", "a;b", "a\n", "--help",
                    "a" * 41, "é"):
            with self.assertRaises(CemuError, msg=repr(bad)):
                clean_name(bad)

    def test_values(self):
        self.assertEqual(check_resolution("2560X1440"), "2560x1440")
        self.assertEqual(check_listen("localhost"), "127.0.0.1")
        for check, bad in ((check_resolution, "big"), (check_resolution, "100x100"),
                           (check_memory, "lots"), (check_memory, "0g"), (check_cpus, "0"),
                           (check_cpus, "-1"), (check_listen, "example.com"), (check_listen, "")):
            with self.assertRaises(CemuError, msg=bad):
                check(bad)

    def test_dangerous_folders(self):
        home = "/home/me"
        for path in ("/", "/home", home, "/etc", "/etc/ssh", "/usr/share", "/var/lib/docker",
                     "/home/me/.ssh", "/home/me/.gnupg/x", "/home/me/.config"):
            self.assertIsNotNone(share_danger(path, home), path)
        for path in ("/home/me/Projects", "/srv/files", "/mnt/disk", "/run/media/me/usb",
                     "/home/me/.config/app"):
            self.assertIsNone(share_danger(path, home), path)
        # Where /home leads to /var/home, as on Fedora Silverblue.
        self.assertIsNone(share_danger("/var/home/me/Projects", "/var/home/me"))
        self.assertIsNotNone(share_danger("/var/home/me", "/var/home/me"))

    def test_share(self):
        with tempfile.TemporaryDirectory() as home:
            home = os.path.realpath(home)
            os.mkdir(home + "/files")
            os.symlink(home, home + "/files/up")
            self.assertEqual(check_share(home + "/files:ro", False, home), (home + "/files", True))
            self.assertEqual(check_share(home + "/files", False, home), (home + "/files", False))
            for bad in (home, home + "/files/up", home + "/files/..", "/"):
                with self.assertRaisesRegex(CemuError, "gives the machine access"):
                    check_share(bad, False, home)
            self.assertEqual(check_share(home, True, home)[0], home)
            with self.assertRaisesRegex(CemuError, "there is no folder"):
                check_share(home + "/none", True, home)

    def test_ports(self):
        free = lambda address, port: port != 7444  # noqa: E731
        self.assertEqual(pick_port("127.0.0.1", None, {}, free), 7443)
        self.assertEqual(pick_port("127.0.0.1", None, {7443: "a"}, free), 7445)
        self.assertEqual(pick_port("127.0.0.1", 9000, {}, free), 9000)
        for port, taken in ((7444, {}), (7443, {7443: "a"}), (0, {}), (70000, {})):
            with self.assertRaises(CemuError):
                pick_port("127.0.0.1", port, taken, free)

    def test_a_used_port_is_seen(self):
        for kind in (socket.SOCK_STREAM, socket.SOCK_DGRAM):
            with socket.socket(socket.AF_INET, kind) as used:
                used.bind(("127.0.0.1", 0))
                if kind == socket.SOCK_STREAM:
                    used.listen()
                self.assertFalse(port_is_free("127.0.0.1", used.getsockname()[1]))
        with self.assertRaisesRegex(CemuError, "not an address of this computer"):
            port_is_free("192.0.2.1", 7443)


if __name__ == "__main__":
    unittest.main()
