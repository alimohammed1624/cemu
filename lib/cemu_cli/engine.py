"""Talk to Podman or Docker, always with argument lists and never a shell."""
import json
import os
import shutil
import subprocess

from . import LABEL, CemuError

os.environ.setdefault("DOCKER_CLI_HINTS", "false")     # no adverts after `docker exec`


class Engine:
    """One container engine."""

    def __init__(self, name):
        self.name = name

    def __repr__(self):
        return f"Engine({self.name})"

    @property
    def rootless_podman(self):
        return self.name == "podman" and os.geteuid() != 0

    def run(self, *args, check=True, input=None, timeout=None):
        """Run quietly and return the finished process."""
        try:
            done = subprocess.run([self.name, *args], input=input, timeout=timeout,
                                  capture_output=True)
        except subprocess.TimeoutExpired:
            raise CemuError(f"{self.name} did not answer within {timeout} seconds",
                            f"it may be busy with another command; try again, or see: {self.name} ps"
                            ) from None
        except OSError as error:
            raise CemuError(f"cannot run {self.name}: {error.strerror}", "see: cemu doctor") from None
        done.stdout = done.stdout.decode(errors="replace")
        done.stderr = done.stderr.decode(errors="replace")
        if check and done.returncode:
            raise engine_error(self.name, done.stderr or done.stdout)
        return done

    def show(self, *args, stdout=None):
        """Run with the user's terminal; return the exit code."""
        try:
            return subprocess.run([self.name, *args], stdout=stdout).returncode
        except OSError as error:
            raise CemuError(f"cannot run {self.name}: {error.strerror}", "see: cemu doctor") from None

    def works(self, thorough=False):
        """None when usable, otherwise the reason.

        Podman's `info` finds more problems, but takes long on a busy computer.
        """
        if not shutil.which(self.name):
            return "not installed"
        if self.name == "docker":
            question = ("version", "--format", "{{.Server.Version}}")
        elif thorough:
            question = ("info", "--format", "{{json .}}")
        else:
            question = ("version", "--format", "{{.Client.Version}}")
        try:
            done = self.run(*question, check=False, timeout=60)
        except CemuError as error:
            return error.message
        # Docker's client answers `info` even when the server does not.
        if done.returncode or "Cannot connect" in done.stderr or "permission denied" in done.stderr:
            return last_line(done.stderr) or "does not answer"
        return None

    def check_loopback(self):
        """Refuse a Docker that shows ports of 127.0.0.1 to the local network."""
        if self.name != "docker":
            return
        version = self.run("version", "--format", "{{.Server.Version}}").stdout.strip()
        major = version.split(".")[0]
        if major.isdigit() and int(major) < 28:
            raise CemuError(f"Docker {version} can show this desktop to other computers in your "
                            "network, even on 127.0.0.1", "update to Docker 28, or use --engine podman")

    # -- our machines ------------------------------------------------------

    def machines(self, timeout=90):
        """`inspect` data of the containers that carry our label."""
        ids = self.run("ps", "-aq", "--no-trunc", "--filter",
                       f"label={LABEL}=machine", timeout=timeout).stdout.split()
        if not ids:
            return []
        # One may disappear between the two commands, so an error is no problem.
        done = self.run("container", "inspect", *ids, check=False, timeout=timeout)
        try:
            found = json.loads(done.stdout or "[]")
        except ValueError:
            raise CemuError(f"{self.name} gave an answer cemu does not understand",
                            f"try: {self.name} ps -a") from None
        return [c for c in found
                if ((c.get("Config") or {}).get("Labels") or {}).get(LABEL) == "machine"]

    def container_exists(self, name):
        return self.run("container", "inspect", "--format", "{{.Id}}", name,
                        check=False).returncode == 0

    def image_exists(self, ref):
        return self.run("image", "inspect", "--format", "{{.Id}}", ref,
                        check=False).returncode == 0

    def volume_labels(self, name):
        """The volume's labels, or None when there is no such volume."""
        done = self.run("volume", "inspect", name, check=False)
        if done.returncode:
            return None
        try:
            return json.loads(done.stdout)[0].get("Labels") or {}
        except (ValueError, IndexError, AttributeError):
            return {}


def last_line(text):
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    lines = [line for line in lines if not line.startswith(("Run 'docker", "See 'docker",
                                                            "time=", "WARN"))] or lines
    return lines[-1] if lines else ""


PORT_HINT = "another program has that port; choose one with --port"
HINTS = (
    (("address already in use", "port is already allocated", "bind() failed", "Failed to bind",
      "listen on requested ports"),
     PORT_HINT),
    (("Cannot connect to the Docker daemon",), "start it: sudo systemctl start docker"),
    (("permission denied while trying to connect",),
     "join the docker group and log in again, or use --engine podman"),
    (("newuidmap", "/etc/subuid", "insufficient UIDs"), "see: cemu doctor"),
    (("no space left",), "free some disk space, then try again"),
    (("controller `cpu`", "cpu controller", "controller `memory`"),
     "this system does not let you limit that; leave out --cpus and --memory"),
    (("manifest unknown", "denied", "name unknown", "not found: manifest", "unauthorized"),
     "check the image name, or build it from a checkout with --build"),
    (("dial tcp", "no such host", "pinging container registry", "TLS handshake"),
     "check the network connection"),
)


def engine_error(name, text):
    line = last_line(text)
    for start in ("Error: ", "Error response from daemon: ", "docker: "):
        line = line.removeprefix(start)
    hint = next((hint for words, hint in HINTS if any(word in text for word in words)), None)
    return CemuError(f"{name}: {line[:400] or 'failed without a message'}", hint)


def pick(name=None):
    """The engine to create with: the one asked for, or Podman, or Docker."""
    if name:
        problem = Engine(name).works()
        if problem:
            raise CemuError(f"{name} cannot be used: {problem}", "see: cemu doctor")
        return Engine(name)
    for candidate in ("podman", "docker"):
        if shutil.which(candidate) and Engine(candidate).works() is None:
            return Engine(candidate)
    raise CemuError("no working Podman or Docker was found", "see: cemu doctor")


def available(name=None):
    """Installed engines to search for machines."""
    return [Engine(e) for e in ([name] if name else ["podman", "docker"]) if shutil.which(e)]
