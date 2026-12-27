"""Shared by the command line's tests. No test talks to a real engine."""
import contextlib
import io
import json
import os
import shutil
import socket
import sys
import tempfile
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(os.path.dirname(HERE))
sys.dont_write_bytecode = True
sys.path.insert(0, os.path.join(ROOT, "lib"))

from cemu_cli import main as cli  # noqa: E402
from cemu_cli.gpu import Gpu, GpuArgs  # noqa: E402


def free_port():
    """A port number nothing on this computer uses now."""
    with socket.create_server(("127.0.0.1", 0)) as server:
        return str(server.getsockname()[1])


class FakeHost:
    """A computer with one AMD GPU, or with nothing."""
    gpu = Gpu("amd", "AMD Test", "/dev/dri/renderD128", access="world")

    def gpus(self):
        return [self.gpu] if self.gpu else []

    def choose(self, want):
        return self.gpu if want != "off" else None

    def arguments(self, want, rootless):
        gpu = self.choose(want)
        return GpuArgs(gpu=gpu, devices=["/dev/dri/renderD128"] if gpu else [])

    def selinux(self):
        return False


class CliCase(unittest.TestCase):
    engines = ("podman", "docker")

    def setUp(self):
        self.folder = tempfile.mkdtemp(prefix="cemu-unit-")
        self.addCleanup(shutil.rmtree, self.folder)
        self.bin = os.path.join(self.folder, "bin")
        self.home = os.path.join(self.folder, "home")
        os.makedirs(self.bin)
        os.makedirs(self.home)
        for engine in self.engines:
            shutil.copy(os.path.join(HERE, "fake_engine.py"), os.path.join(self.bin, engine))
        os.symlink(sys.executable, os.path.join(self.bin, "python3"))
        env = {"PATH": self.bin, "HOME": self.home, "FAKE_STATE": self.folder, "LANG": "C.UTF-8"}
        for patch in (mock.patch.dict(os.environ, env, clear=True),
                      mock.patch.object(cli, "Host", FakeHost)):
            patch.start()
            self.addCleanup(patch.stop)

    def cemu(self, *argv, answer=None):
        """(exit code, stdout, stderr)."""
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = cli.main(list(argv))
        return code, out.getvalue(), err.getvalue()

    def ok(self, *argv):
        code, out, err = self.cemu(*argv)
        self.assertEqual(code, 0, err)
        return out

    def calls(self, action=None):
        try:
            with open(os.path.join(self.folder, "calls.jsonl")) as handle:
                found = [json.loads(line) for line in handle]
        except FileNotFoundError:
            return []
        return [c for c in found if action is None or c[1] == action]

    def state(self, engine="podman"):
        with open(os.path.join(self.folder, engine + ".json")) as handle:
            return json.load(handle)

    def change(self, function, engine="podman"):
        state = self.state(engine)
        function(state)
        with open(os.path.join(self.folder, engine + ".json"), "w") as handle:
            json.dump(state, handle)
