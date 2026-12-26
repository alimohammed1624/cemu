"""One existing machine: find it, ask it things, act on it."""
import json
import re
import subprocess
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from urllib.parse import urlsplit, urlunsplit

from . import LABEL, CemuError
from .engine import available
from .plan import PREFIX, Plan, clean_name, is_local

INSIDE_ENV = ("TERM", "COLORTERM")


def say(text):
    """Progress and notes go to stderr, so stdout stays usable in scripts."""
    print(text, file=sys.stderr, flush=True)


class Machine:
    def __init__(self, engine, data):
        self.engine = engine
        self.id = data["Id"]
        self.container = data.get("Name", "").lstrip("/")
        self.name = self.container.removeprefix(PREFIX)
        config = data.get("Config") or {}
        labels = config.get("Labels") or {}
        self.env = dict(e.split("=", 1) for e in config.get("Env") or [] if "=" in e)
        self.plan = Plan.from_label(labels.get(f"{LABEL}.plan", "")) \
            or Plan(name=self.name, image=config.get("Image", ""), engine=engine.name)
        self.state = (data.get("State") or {}).get("Status", "unknown")
        self.exit_code = (data.get("State") or {}).get("ExitCode")
        self.created = data.get("Created", "")
        policy = ((data.get("HostConfig") or {}).get("RestartPolicy") or {}).get("Name", "")
        self.restart_policy = policy

    @property
    def running(self):
        return self.state == "running"

    # -- inside ------------------------------------------------------------

    def execute(self, *command, user=None, timeout=30):
        """Run something quietly inside; never raises for its exit code."""
        args = ["exec"] + (["--user", user] if user else []) + [self.id, *command]
        try:
            return self.engine.run(*args, check=False, timeout=timeout)
        except CemuError:
            return subprocess.CompletedProcess(args, 124, "", "no answer in time")

    def report(self):
        """What `cemu-status --json` says, or None."""
        if not self.running:
            return None
        try:
            answer = json.loads(self.execute("cemu-status", "--json").stdout)
        except ValueError:
            return None
        return answer if isinstance(answer, dict) else None

    def address(self):
        """The address to open on this computer, with its access code."""
        done = self.execute("cemu-url")
        url = next((line.strip() for line in done.stdout.splitlines() if "://" in line), "")
        if done.returncode or not url:
            raise CemuError(f"'{self.name}' has no address yet", f"see: cemu logs {self.name}")
        return self.outside(url)

    def outside(self, url):
        """The machine knows its own port, not the one published on the host."""
        if self.plan.port is None:
            return url
        parts = urlsplit(url)
        return urlunsplit(parts._replace(netloc=f"{self.host}:{self.plan.port}"))

    @property
    def host(self):
        listen = self.plan.listen
        if is_local(listen) and ":" not in listen or listen == "0.0.0.0":
            return "127.0.0.1"
        if listen == "::":
            return "[::1]"
        return f"[{listen}]" if ":" in listen else listen

    def user(self):
        """The desktop user's (name, home, shell), as the machine has it now."""
        uid = self.env.get("CEMU_UID", "1000")
        entry = self.execute("getent", "passwd", uid).stdout.strip().split(":")
        if len(entry) < 7:
            raise CemuError(f"'{self.name}' has no desktop user yet", "wait a moment, then try again")
        return entry[0], entry[5], entry[6] or "/bin/sh"

    def user_exec_args(self, command, terminal, stdin=True):
        """`exec` arguments to run a command as the desktop user, in their home."""
        name, home, shell = self.user()
        args = ["exec"]
        if stdin:
            args.append("--interactive")
        if terminal:
            args.append("--tty")
        args += ["--user", name, "--workdir", home, "--env", f"HOME={home}",
                 "--env", f"USER={name}", "--env", f"LOGNAME={name}", "--env", f"SHELL={shell}"]
        for variable in INSIDE_ENV:
            args += ["--env", variable] if terminal else []
        return args + [self.id, *(command or [shell, "-l"])]

    # -- start and stop ----------------------------------------------------

    def start(self):
        self.engine.run("start", self.id, timeout=120)
        self.state = "running"

    def ensure_started(self):
        if self.running:
            return
        if self.state == "paused":
            raise CemuError(f"'{self.name}' is paused",
                            f"resume it with: {self.engine.name} unpause {self.container}")
        say(f"Starting '{self.name}'...")
        self.start()
        self.wait()

    def wait(self, seconds=180, pause=0.5):
        """Wait until the desktop is ready; explain when it will not be."""
        end = time.monotonic() + seconds
        report = None
        while time.monotonic() < end:
            report = self.report()
            if report and report.get("ready"):
                return report
            state = self.engine.run("container", "inspect", "--format",
                                    "{{.State.Status}}", self.id, check=False).stdout.strip()
            if state in ("exited", "dead", "stopped", ""):
                raise CemuError(f"'{self.name}' stopped while starting: {self.last_log()}",
                                f"see: cemu logs {self.name}")
            time.sleep(pause)
        errors = "; ".join(map(str, (report or {}).get("errors") or []))
        raise CemuError(f"'{self.name}' was not ready after {seconds} seconds"
                        + (f": {errors}" if errors else ""), f"see: cemu logs {self.name}")

    def last_log(self):
        done = self.engine.run("logs", "--tail", "20", self.id, check=False, timeout=30)
        lines = [l.strip() for l in (done.stdout + done.stderr).splitlines() if l.strip()]
        errors = [l for l in lines if re.search(r"error|fail|cannot|missing", l, re.I)]
        return re.sub(r"[\x00-\x1f\x7f]", "", (errors or lines or ["it wrote no message"])[-1])[:300]

    def summary(self):
        plan = self.plan
        address = f"http://{self.host}:{plan.port}" if plan.port else None
        return {"name": self.name, "state": self.state, "engine": self.engine.name,
                "container": self.container, "image": plan.image, "distro": plan.distro,
                "address": address, "network": "tailscale" if plan.tailscale else "direct",
                "gpu": plan.gpu, "share": plan.share, "home_volume": plan.volume,
                "created": self.created}


skipped = []    # engines that did not answer, so "no machines" is not claimed for them


def every(engine=None):
    """All machines of all engines; an engine that is down is only mentioned."""
    skipped.clear()

    def ask(candidate):
        # A busy disk can hold an engine up for long, which is no reason to give up.
        notice = threading.Timer(5, say, [f"Waiting for {candidate.name}..."])
        notice.daemon = True
        notice.start()
        try:
            return [Machine(candidate, data) for data in candidate.machines()]
        except CemuError as error:
            if engine:
                raise
            skipped.append(candidate.name)
            say(f"cemu: skipping {candidate.name}: {error.message}")
            return []
        finally:
            notice.cancel()

    # Both at once, so that a slow engine does not add to the other's time.
    with ThreadPoolExecutor(2) as pool:
        found = [machine for part in pool.map(ask, available(engine)) for machine in part]
    return sorted(found, key=lambda m: (m.name, m.engine.name))


def none_yet():
    if skipped:
        return CemuError(f"no machines found, but {' and '.join(skipped)} did not answer",
                         "see: cemu doctor")
    return CemuError("there are no machines yet", "make one with: cemu create")


def find(name=None, engine=None):
    """The machine with this name, or the only one there is."""
    machines = every(engine)
    if name is None:
        if len(machines) == 1:
            return machines[0]
        if not machines:
            raise none_yet()
        raise CemuError("which machine? There are: " + ", ".join(m.name for m in machines),
                        "add its name to the command", 2)
    wanted = clean_name(name)
    matching = [m for m in machines if m.name == wanted]
    if not matching:
        have = ", ".join(m.name for m in machines)
        if skipped:
            raise CemuError(f"no machine '{wanted}' found, but {' and '.join(skipped)} did not answer",
                            "see: cemu doctor")
        raise CemuError(f"there is no machine '{wanted}'",
                        f"you have: {have}" if have else "make one with: cemu create")
    if len(matching) > 1:
        raise CemuError(f"both Podman and Docker have a machine '{wanted}'",
                        "add --engine podman or --engine docker", 2)
    return matching[0]
