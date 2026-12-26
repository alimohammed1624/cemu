"""install.sh, always with a temporary HOME."""
import os
import subprocess
import tempfile
import unittest

from support import ROOT


class InstallTest(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="cemu-unit-")
        self.addCleanup(temporary.cleanup)
        self.home = temporary.name
        self.link = os.path.join(self.home, ".local/bin/cemu")
        self.other = os.path.join(self.home, "other")
        os.makedirs(self.other)

    def install(self, *args):
        env = {"HOME": self.home, "PATH": f"{self.other}:/usr/bin:/bin"}
        return subprocess.run([os.path.join(ROOT, "install.sh"), *args], env=env,
                              capture_output=True, text=True)

    def program(self, path):
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w") as handle:
            handle.write("#!/bin/sh\necho emulator\n")
        os.chmod(path, 0o755)

    def test_install_twice_run_and_uninstall(self):
        for _ in range(2):
            done = self.install()
            self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual(os.path.realpath(self.link), os.path.join(ROOT, "cemu"))
        shown = subprocess.run([self.link, "--version"], capture_output=True, text=True)
        self.assertTrue(shown.stdout.startswith("cemu "), shown.stderr)
        self.assertEqual(self.install("--uninstall").returncode, 0)
        self.assertFalse(os.path.lexists(self.link))
        self.assertEqual(self.install("--uninstall").returncode, 0)

    def test_foreign_file_stays(self):
        self.program(self.link)
        for args in ([], ["--name", "cemu"], ["--uninstall"]):
            done = self.install(*args)
            self.assertEqual(done.returncode, 1)
            self.assertFalse(os.path.islink(self.link))
        os.unlink(self.link)
        os.symlink("/nowhere", self.link)
        self.assertEqual(self.install().returncode, 1)

    def test_emulator_elsewhere_in_path(self):
        self.program(os.path.join(self.other, "cemu"))
        done = self.install()
        self.assertEqual(done.returncode, 1)
        self.assertIn("Wii U", done.stderr)
        self.assertFalse(os.path.lexists(self.link))
        self.assertEqual(self.install("--name", "cemu-desktop").returncode, 0)
        self.assertTrue(os.path.islink(self.link + "-desktop"))
        self.assertIn("same name", self.install("--name", "cemu").stdout)

    def test_capital_cemu_is_only_mentioned(self):
        self.program(os.path.join(self.other, "Cemu"))
        done = self.install()
        self.assertEqual(done.returncode, 0)
        self.assertIn("Wii U", done.stdout)


if __name__ == "__main__":
    unittest.main()
