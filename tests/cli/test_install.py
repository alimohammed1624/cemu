"""install.sh, always with a temporary HOME."""
import os
import subprocess
import tarfile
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

    # -- from a pipe, as in `curl ... | sh` ----------------------------------

    def piped(self, *args, archive=None, cut=None):
        if archive is None:
            archive = os.path.join(self.home, "main.tar.gz")
            with tarfile.open(archive, "w:gz") as file:
                for name in ("cemu", "install.sh", "lib", "images"):
                    file.add(os.path.join(ROOT, name), f"cemu-main/{name}")
        with open(os.path.join(ROOT, "install.sh")) as file:
            script = file.read()[:cut]
        env = {"HOME": self.home, "PATH": f"{self.other}:/usr/bin:/bin", "CEMU_ARCHIVE": f"file://{archive}"}
        return subprocess.run(["sh", "-s", "--", *args], input=script, env=env, cwd=self.home,
                              capture_output=True, text=True)

    def test_pipe_installs_updates_and_uninstalls(self):
        program = os.path.join(self.home, ".local/lib/cemu")
        for _ in range(2):
            done = self.piped()
            self.assertEqual(done.returncode, 0, done.stderr)
            self.assertEqual(os.path.realpath(self.link), os.path.join(program, "cemu"))
        self.piped("--name", "cemu-desktop")
        self.assertEqual(os.listdir(os.path.dirname(program)), ["cemu"])
        shown = subprocess.run([self.link, "--version"], capture_output=True, text=True)
        self.assertTrue(shown.stdout.startswith("cemu "), shown.stderr)
        self.assertEqual(self.piped("--uninstall").returncode, 0)
        self.assertEqual(os.listdir(os.path.dirname(self.link)), [])
        self.assertFalse(os.path.exists(program))

    def test_pipe_failed_download_keeps_the_old_copy(self):
        self.piped()
        broken = os.path.join(self.home, "broken")
        with open(broken, "w") as file:
            file.write("not an archive")
        for archive in (broken, broken + "-missing"):
            self.assertEqual(self.piped(archive=archive).returncode, 1)
            self.assertTrue(os.path.isfile(os.path.realpath(self.link)))
            self.assertEqual(os.listdir(os.path.join(self.home, ".local/lib")), ["cemu"])

    def test_pipe_cut_short_does_nothing(self):
        self.piped(cut=-len('main "$@"\n'))
        self.assertFalse(os.path.exists(os.path.join(self.home, ".local")))

    def test_pipe_leaves_foreign_files(self):
        program = os.path.join(self.home, ".local/lib/cemu")
        os.makedirs(program)
        self.assertEqual(self.piped().returncode, 1)
        self.assertEqual(os.listdir(program), [])
        os.rmdir(program)
        self.program(self.link)
        done = self.piped()
        self.assertEqual(done.returncode, 1)
        self.assertIn("| sh -s -- --name", done.stderr)
        self.assertFalse(os.path.exists(program))


if __name__ == "__main__":
    unittest.main()
