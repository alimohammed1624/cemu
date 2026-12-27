import io
import json
import os
import subprocess
import tarfile
import time
import unittest
from unittest import mock

from support import CliCase, cli, free_port
from cemu_cli import LABEL


class CommandTest(CliCase):
    def create(self, *more):
        return self.ok("create", "work", "--no-open", *more)

    # -- create

    def test_create_prints_the_address_with_the_published_port(self):
        port = free_port()
        out = self.create("--port", port)
        self.assertEqual(out, f"http://127.0.0.1:{port}/#code=SECRET\n")
        create = self.calls("create")[0]
        self.assertEqual(create[0], "podman")
        self.assertIn("ghcr.io/alimohammed1624/cemu:arch", create)
        self.assertEqual(self.state()["volumes"], {"cemu-work-home": {LABEL: "home"}})

    def test_docker_when_podman_is_missing(self):
        os.unlink(os.path.join(self.bin, "podman"))
        self.create()
        create = self.calls("create")[0]
        self.assertEqual(create[0], "docker")
        self.assertIn(f"CEMU_UID={os.getuid() or 1000}", create)

    def test_no_engine(self):
        for engine in self.engines:
            os.unlink(os.path.join(self.bin, engine))
        code, _, err = self.cemu("create", "work")
        self.assertEqual(code, 1)
        self.assertIn("cemu doctor", err)

    def test_an_image_built_here_comes_first(self):
        self.create()
        self.change(lambda s: s["images"].append("localhost/cemu:ubuntu"))
        self.ok("create", "two", "--distro", "ubuntu", "--no-open")
        self.assertEqual(self.calls("create")[1][-1], "localhost/cemu:ubuntu")

    def test_two_machines_get_two_ports(self):
        self.create()
        self.ok("create", "two", "--no-open", "--engine", "docker")
        ports = [m["address"] for m in json.loads(self.ok("list", "--json"))]
        self.assertEqual(len(set(ports)), 2)

    def test_same_name_is_refused_across_engines(self):
        self.create()
        code, _, err = self.cemu("create", "work", "--engine", "docker")
        self.assertEqual(code, 1)
        self.assertIn("already a machine 'work'", err)

    def test_foreign_container_and_volume_are_refused(self):
        self.create()
        self.change(lambda s: s["containers"]["cemu-work"]["Config"].update(Labels={}))
        self.assertIn("not cemu's", self.cemu("create", "work")[2])
        self.change(lambda s: (s["containers"].clear(), s["volumes"].update({"cemu-work-home": {}})))
        self.assertIn("not cemu's", self.cemu("create", "work")[2])
        self.assertEqual(len(self.calls("create")), 1)

    def test_failed_start_leaves_nothing(self):
        with mock.patch.dict(os.environ, FAKE_FAIL="start"):
            code, _, err = self.cemu("create", "work")
        self.assertEqual(code, 1)
        self.assertIn("--port", err)
        self.assertEqual((self.state()["containers"], self.state()["volumes"]), ({}, {}))

    def test_a_port_taken_meanwhile_is_replaced(self):
        with mock.patch.dict(os.environ, FAKE_START_FAILS_ONCE="1"):
            self.create()
        first, second = [c[c.index("--publish") + 1] for c in self.calls("create")]
        self.assertNotEqual(first, second)
        self.assertEqual(len(self.state()["containers"]), 1)

    def test_a_port_the_user_gave_is_not_replaced(self):
        with mock.patch.dict(os.environ, FAKE_START_FAILS_ONCE="1"):
            self.assertEqual(self.cemu("create", "work", "--port", free_port())[0], 1)
        self.assertEqual(len(self.calls("create")), 1)

    def test_failed_start_keeps_an_older_home(self):
        self.create()
        self.ok("remove", "work", "--yes")
        with mock.patch.dict(os.environ, FAKE_FAIL="start"):
            self.cemu("create", "work")
        self.assertIn("cemu-work-home", self.state()["volumes"])

    def test_machine_that_dies_is_explained(self):
        with mock.patch.dict(os.environ, FAKE_DIES="1"):
            code, _, err = self.cemu("create", "work")
        self.assertEqual(code, 1)
        self.assertIn("the display server failed", err)
        self.assertIn("cemu logs work", err)

    def test_listen_warns(self):
        with mock.patch.object(cli.planning, "port_is_free", return_value=True):
            _, _, err = self.cemu("create", "work", "--no-open", "--listen", "0.0.0.0", "--port", "7470")
        self.assertIn("plain HTTP", err)

    def test_risky_share_needs_yes(self):
        code, _, err = self.cemu("create", "work", "--share", self.home)
        self.assertEqual(code, 2)
        self.assertIn("--yes", err)
        self.assertEqual(self.calls("create"), [])

    def test_tailscale_key_stays_secret(self):
        key = "tskey-auth-TOPSECRET"
        path = os.path.join(self.folder, "key")
        with open(path, "w") as handle:
            handle.write(key + "\n")
        code, out, err = self.cemu("create", "work", "--no-open", "--tailscale-key-file", path)
        self.assertEqual(code, 0, err)
        with open(os.path.join(self.folder, "calls.jsonl")) as handle:
            calls = handle.read()
        for text in (calls, json.dumps(self.state()), out, err, self.ok("compose", "work"),
                     self.ok("status", "work", "--json")):
            self.assertNotIn("TOPSECRET", text)
        self.assertNotIn("--publish", self.calls("create")[0])
        with tarfile.open(os.path.join(self.folder, "cp.tar")) as archive:
            entry = archive.getmember("cemu/ts-authkey")
            self.assertEqual((entry.mode, entry.uid), (0o600, 0))
            self.assertEqual(archive.extractfile(entry).read().decode(), key + "\n")

    def test_tailscale_without_a_key_uses_a_link(self):
        with mock.patch("sys.stdin", io.StringIO("")), \
                mock.patch.dict(os.environ, FAKE_LINK="https://login.tailscale.com/a/123"):
            code, _, err = self.cemu("create", "work", "--no-open", "--tailscale")
        self.assertEqual(code, 0, err)
        self.assertEqual(err.count("https://login.tailscale.com/a/123"), 1)
        self.assertNotIn("TS_AUTHKEY_FILE", json.dumps(self.calls("create")))
        self.assertEqual(self.calls("cp"), [])

    # -- finding and removing

    def test_name_may_be_left_out(self):
        self.assertIn("no machines yet", self.cemu("status")[2])
        self.create()
        self.assertIn("work", self.ok("status"))
        self.ok("create", "two", "--no-open")
        self.assertIn("which machine", self.cemu("status")[2])

    def test_only_labelled_containers_are_ever_seen(self):
        self.create()
        foreign = {"Id": "f" * 64, "Name": "cemu-foreign", "State": {"Status": "running"},
                   "Config": {"Labels": {}}}
        self.change(lambda s: s["containers"].update({"cemu-foreign": foreign}))
        with mock.patch.dict(os.environ, FAKE_BAD_FILTER="1"):   # an engine that ignores the filter
            self.assertEqual(self.ok("list", "--names"), "work\n")
            for command in (["remove", "foreign", "--yes", "--volumes"], ["stop", "foreign"],
                            ["run", "foreign", "--", "id"], ["restart", "cemu-foreign"]):
                self.assertEqual(self.cemu(*command)[0], 1, command)
        self.assertIn("cemu-foreign", self.state()["containers"])

    def test_remove_needs_a_yes(self):
        self.create()
        with mock.patch("sys.stdin", io.StringIO("y\n")):
            code, _, err = self.cemu("remove", "work")
        self.assertEqual(code, 2)
        self.assertIn("nothing was removed", err)
        terminal = mock.Mock(isatty=lambda: True)
        with mock.patch("sys.stdin", terminal):
            for answer, code in (("", 1), ("n", 1), ("y", 0)):
                with mock.patch("builtins.input", return_value=answer):
                    self.assertEqual(self.cemu("remove", "work")[0], code, answer)
        self.assertEqual(self.state()["containers"], {})

    def test_remove_keeps_the_home_unless_told(self):
        self.create()
        _, _, err = self.cemu("remove", "work", "--yes")
        self.assertIn("keeps the home folder", err)
        self.assertIn("cemu-work-home", self.state()["volumes"])
        self.assertNotIn("--volumes", self.calls("rm")[0])
        self.create()
        _, _, err = self.cemu("remove", "work", "--yes", "--volumes")
        self.assertIn("ALL FILES", err)
        self.assertEqual(self.state()["volumes"], {})

    def test_remove_never_touches_a_foreign_volume(self):
        self.create()
        self.change(lambda s: s["volumes"].update({"cemu-work-home": {}}))
        self.ok("remove", "work", "--yes", "--volumes")
        self.assertIn("cemu-work-home", self.state()["volumes"])

    def test_remove_deletes_only_the_mounted_volume(self):
        self.create()
        self.change(lambda s: s["containers"]["cemu-work"].update({"Mounts": []}))
        self.ok("remove", "work", "--yes", "--volumes")
        self.assertIn("cemu-work-home", self.state()["volumes"])

    def test_builds_here_when_the_download_fails(self):
        real = subprocess.run

        def run(argv, **options):       # the tests replace stderr by a StringIO
            options["stdout"] = subprocess.DEVNULL if argv[1] == "build" else options.get("stdout")
            return real(argv, **options)

        with mock.patch.dict(os.environ, {"FAKE_FAIL": "pull", "FAKE_MESSAGE": "Error: denied"}), \
                mock.patch("cemu_cli.engine.subprocess.run", side_effect=run):
            code, _, err = self.cemu("create", "work", "--distro", "ubuntu")
        self.assertEqual(code, 0, err)
        self.assertIn("built here instead", err)
        self.assertEqual(self.calls("create")[0][-1], "localhost/cemu:ubuntu")

    def test_a_named_image_is_never_replaced_by_a_build(self):
        with mock.patch.dict(os.environ, {"FAKE_FAIL": "pull", "FAKE_MESSAGE": "Error: denied"}):
            code, _, _ = self.cemu("create", "work", "--image", "ghcr.io/someone/thing:1")
        self.assertNotEqual(code, 0)
        self.assertEqual(self.calls("build"), [])

    def test_old_docker_is_refused_on_loopback(self):
        with mock.patch.dict(os.environ, {"FAKE_VERSION": "27.5.1"}):
            code, _, err = self.cemu("create", "old", "--engine", "docker")
        self.assertNotEqual(code, 0)
        self.assertIn("Docker 28", err)
        self.assertEqual(self.calls("create"), [])

    def test_remove_requires_a_name(self):
        self.create()
        self.assertEqual(self.cemu("remove", "--yes")[0], 2)

    def test_same_name_in_both_engines(self):
        self.create()
        self.ok("create", "two", "--no-open", "--engine", "docker")
        data = self.state("docker")["containers"]["cemu-two"]
        self.change(lambda s: s.update(containers={"cemu-work": {**data, "Name": "/cemu-work"}}),
                    "docker")
        self.assertIn("--engine", self.cemu("stop", "work")[2])
        self.ok("stop", "work", "--engine", "docker")
        self.assertEqual(self.state()["containers"]["cemu-work"]["State"]["Status"], "running")

    def test_a_broken_engine_does_not_hide_the_other(self):
        self.create()
        with mock.patch.dict(os.environ, FAKE_BROKEN="docker"):
            code, out, err = self.cemu("list", "--names")
            self.assertEqual((code, out), (0, "work\n"))
            self.assertIn("skipping docker", err)
            self.assertIn("docker did not answer", self.cemu("stop", "other")[2])

    def test_a_slow_engine_does_not_hold_up_the_other(self):
        self.create()
        with mock.patch.dict(os.environ, FAKE_SLOW="docker"), \
                mock.patch("cemu_cli.machine.GRACE", 0.1):
            began = time.monotonic()
            self.ok("stop", "work")
            self.assertLess(time.monotonic() - began, 2.5)
            began = time.monotonic()
            self.ok("remove", "work", "--yes")          # this one makes sure
            self.assertGreater(time.monotonic() - began, 2.5)

    # -- inside

    def test_run_passes_arguments_and_exit_code(self):
        self.create()
        self.assertEqual(self.cemu("run", "work", "--", "exit", "42")[0], 42)
        self.ok("run", "work", "--", "printf", "%s", "a b; $(c)", "--json")
        call = self.calls("exec")[-1]
        self.assertEqual(call[-4:], ["printf", "%s", "a b; $(c)", "--json"])
        self.assertIn("cemu-run", call)
        self.assertNotIn("--tty", call)

    def test_run_without_hyphens_explains(self):
        self.assertIn("cemu run work -- ls -l", self.cemu("run", "work", "ls", "-l")[2])
        self.assertIn("no command", self.cemu("run", "work")[2])

    def test_enter_uses_the_users_shell_and_starts_the_machine(self):
        self.create()
        self.ok("stop", "work")
        self.ok("enter", "work")
        self.assertEqual(self.calls("exec")[-1][-2:], ["/usr/bin/fish", "-l"])
        self.assertEqual(len(self.calls("start")), 2)

    def test_launch(self):
        self.create()
        self.ok("launch", "work", "--", "firefox", "--new-window")
        self.assertEqual(self.calls("exec")[-1][-3:], ["cemu-run", "firefox", "--new-window"])
        self.assertEqual(self.cemu("launch", "work", "--", "missing")[0], 127)

    # -- the rest

    def test_gpu(self):
        self.create()
        self.assertIn("draws on the GPU", self.ok("gpu", "work"))
        with mock.patch.dict(os.environ, FAKE_SOFTWARE="1"):
            code, out, _ = self.cemu("gpu", "work", "--json")
        self.assertEqual(code, 1)
        self.assertFalse(json.loads(out)["machine"]["hardware"])

    def test_docker_autostart(self):
        self.create("--engine", "docker")
        self.ok("autostart", "work")
        self.assertIn("Autostart: on", self.ok("status"))
        self.ok("autostart", "work", "--off")
        self.assertIn("Autostart: off", self.ok("status"))

    def test_podman_autostart_writes_and_removes_only_its_unit(self):
        systemctl = os.path.join(self.bin, "systemctl")
        with open(systemctl, "w") as handle:
            handle.write("#!/bin/sh\nexit 0\n".replace("/bin/sh", os.path.realpath("/bin/sh")))
        os.chmod(systemctl, 0o755)
        self.create()
        with mock.patch.object(cli.autostart.os, "geteuid", return_value=1000):
            path = cli.autostart.unit_path("cemu-work")
            self.assertTrue(path.startswith(self.home))
            self.ok("autostart", "work")
            with open(path) as handle:
                self.assertIn("podman start cemu-work\n", handle.read())
            self.ok("remove", "work", "--yes")
            self.assertFalse(os.path.exists(path))
            self.create()
            with open(path, "w") as handle:
                handle.write("[Unit]\n")
            self.assertIn("not cemu's", self.cemu("autostart", "work")[2])
            self.ok("remove", "work", "--yes")
            self.assertTrue(os.path.exists(path))

    def test_errors_are_short(self):
        for argv in (["nonsense"], ["create", "--port", "x"], ["create", "--bad"],
                     ["open", "none"], ["create", "A B"]):
            code, out, err = self.cemu(*argv)
            self.assertNotEqual(code, 0)
            self.assertEqual(out, "")
            self.assertLessEqual(err.count("\n"), 2, err)
            self.assertNotIn("Traceback", err)

    def test_help_and_completion(self):
        self.assertIn("cemu create", self.ok("--help"))
        for shell in ("bash", "zsh", "fish"):
            text = self.ok("completion", shell)
            for word in ("autostart", "resolution", "list --names"):
                self.assertIn(word, text, shell)


if __name__ == "__main__":
    unittest.main()
