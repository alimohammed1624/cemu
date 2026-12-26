#!/usr/bin/env python3
"""Run every command against a real machine of a real engine.

    python3 tests/cli/real_machine.py inside podman localhost/cemu:arch [--program foot]
    python3 tests/cli/real_machine.py life podman localhost/cemu:arch

`inside` tries what happens in a machine, `life` how one comes and goes; they
may run at the same time. Each makes the machine cemu-test-cli-ENGINE-PART and
removes it at the end, with its volume. It touches nothing else. The systemd unit of `autostart` is tried from
the runtime folder in /run, not from your home.
"""
import argparse
import json
import os
import pty
import subprocess
import sys
import tempfile
import time
import urllib.request

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
options = argparse.ArgumentParser()
options.add_argument("part", choices=("inside", "life"))
options.add_argument("engine", choices=("podman", "docker"))
options.add_argument("image")
options.add_argument("--program", default="sleep 30", help="what `launch` starts")
options.add_argument("--no-gpu", action="store_true", help="this computer has no GPU to share")
options = options.parse_args()

NAME = f"test-cli-{options.engine}-{options.part}"
CONTAINER = f"cemu-{NAME}"
failures = 0


def cemu(*args, input=None, env=None, timeout=240):
    return subprocess.run([ROOT + "/cemu", *args], capture_output=True, text=True, input=input,
                          stdin=subprocess.DEVNULL if input is None else None,
                          env={**os.environ, **(env or {})}, timeout=timeout)


def engine(*args):
    return subprocess.run([options.engine, *args], capture_output=True, text=True, timeout=90)


def check(what, good, seen=""):
    global failures
    failures += not good
    seen = " | ".join(str(seen).strip().splitlines())[:300]
    print(f"{'ok  ' if good else 'FAIL'} {time.monotonic() - began:5.1f}s {what}: {seen}", flush=True)


def in_terminal(*args, typed):
    """Run cemu in a real terminal and type into it."""
    pid, terminal = pty.fork()
    if pid == 0:
        os.execv(ROOT + "/cemu", ["cemu", *args])
    seen = os.read(terminal, 4096)          # the prompt
    os.write(terminal, typed.encode())
    while True:
        try:
            part = os.read(terminal, 4096)
        except OSError:
            break
        if not part:
            break
        seen += part
    return os.waitstatus_to_exitcode(os.waitpid(pid, 0)[1]), seen.decode(errors="replace")


def fetch(url):
    try:
        with urllib.request.urlopen(url.split("#")[0], timeout=10) as answer:
            return answer.status
    except urllib.error.HTTPError as error:      # a page that wants the code is an answer too
        return error.code
    except OSError as error:
        return error


def clean():
    if engine("container", "inspect", CONTAINER).returncode == 0:
        cemu("remove", NAME, "--engine", options.engine, "--yes")
    engine("volume", "rm", CONTAINER + "-home")


def create(shared):
    """The address of a new machine, or None."""
    done = cemu("create", NAME, "--engine", options.engine, "--image", options.image, "--share", shared,
                "--memory", "4g", "--cpus", "4", "--resolution", "1600x900")
    check("create", done.returncode == 0, done.stdout + done.stderr)
    return None if done.returncode else done.stdout.strip()


def inside(shared):
    url = create(shared)
    if not url:
        return
    status = json.loads(cemu("status", NAME, "--json").stdout)
    check("status --json", status["ready"] and status["url"] == url, status["inside"])
    check("page answers on the host", isinstance(fetch(url), int), f"{fetch(url)} {url}")
    check("status", "Address:" in cemu("status", NAME).stdout, cemu("status", NAME).stdout)
    listed = json.loads(cemu("list", "--json").stdout)
    check("list", NAME in [m["name"] for m in listed], cemu("list").stdout)
    done = cemu("open", NAME, "--print")
    check("open --print", done.stdout.strip() == url, done.stdout)

    done = cemu("run", NAME, "--", "sh", "-c", 'id; echo "$HOME $USER"; pwd; nproc; exit 7')
    check("run, exit code 7", done.returncode == 7 and "uid=" in done.stdout, done.stdout)
    done = cemu("run", NAME, "--", "cat", input="from stdin\n")
    check("run, standard input", done.stdout == "from stdin\n", done.stdout)
    done = cemu("run", NAME, "--", "sh", "-c", "echo inside > /shared/made-inside && cat /shared/made-outside")
    made = os.path.join(shared, "made-inside")
    owner = os.stat(made).st_uid if os.path.exists(made) else None
    check("shared folder, both ways, owner kept", done.stdout == "outside\n" and owner == os.getuid(),
          f"owner {owner} {done.stderr}")
    code, seen = in_terminal("enter", NAME, typed="tty; stty size; echo $((6*7)); exit 5\n")
    check("enter, in a terminal", code == 5 and "42" in seen and "/dev/pts" in seen, seen)
    program = options.program.split()
    done = cemu("launch", NAME, "--", *program)
    time.sleep(2)
    # Read /proc rather than use ps, which small images do not have.
    seen = cemu("run", NAME, "--", "sh", "-c",
                'for p in /proc/[0-9]*; do tr "\\0" " " < $p/cmdline; stat -c " uid=%u" $p; done').stdout
    mine = [line for line in seen.splitlines() if program[0] in line and "uid=0" not in line]
    check("launch", done.returncode == 0 and bool(mine), done.stderr + " ".join(mine))
    check("launch of a missing program", cemu("launch", NAME, "--", "no-such").returncode == 127)
    check("logs", cemu("logs", NAME, "--tail", "5").returncode == 0, cemu("logs", NAME, "--tail", "5").stdout)
    done = cemu("gpu", NAME)
    check("gpu", options.no_gpu or done.returncode == 0 and "draws on the GPU" in done.stdout, done.stdout)
    compose = cemu("compose", NAME).stdout
    with tempfile.NamedTemporaryFile("w", suffix=".yaml") as file:
        file.write(compose)
        file.flush()
        parsed = subprocess.run(["docker", "compose", "-f", file.name, "config", "--quiet"],
                                capture_output=True, text=True)
    check("compose file is valid", parsed.returncode == 0 and CONTAINER in compose, parsed.stderr)


def life(shared):
    url = create(shared)
    if not url:
        return
    done = cemu("create", NAME, "--engine", options.engine, "--image", options.image)
    check("create again is refused", done.returncode == 1, done.stderr)
    cemu("run", NAME, "--", "sh", "-c", "echo kept > ~/kept")
    cemu("run", NAME, "--", "sudo", "touch", "/installed")
    done = cemu("stop", NAME)
    check("stop", done.returncode == 0, done.stderr)
    done = cemu("start", NAME)
    check("start", done.returncode == 0 and done.stdout.strip() == url, done.stdout + done.stderr)
    done = cemu("restart", NAME)
    check("restart", done.returncode == 0 and done.stdout.strip() == url, done.stdout + done.stderr)
    done = cemu("run", NAME, "--", "sh", "-c", "ls /installed; cat ~/kept")
    check("changes survive a restart", done.stdout == "/installed\nkept\n", done.stdout + done.stderr)
    autostart()

    done = cemu("remove", NAME)
    check("remove without a terminal does nothing", done.returncode == 2, done.stderr)
    done = cemu("remove", NAME, "--yes")
    volume = engine("volume", "inspect", CONTAINER + "-home").returncode == 0
    check("remove keeps the home folder", done.returncode == 0 and volume, done.stderr)
    done = cemu("create", NAME, "--engine", options.engine, "--image", options.image, "--gpu", "off", "--json")
    kept = cemu("run", NAME, "--", "sh", "-c", "cat ~/kept; ls /dev/dri 2>&1").stdout
    check("create again finds the home folder; --gpu off", done.returncode == 0 and "kept" in kept
          and "renderD" not in kept, kept)
    done = cemu("remove", NAME, "--yes", "--volumes")
    volume = engine("volume", "inspect", CONTAINER + "-home").returncode == 0
    check("remove --volumes", done.returncode == 0 and not volume, done.stderr)


def autostart():
    if options.engine == "docker":
        policy = lambda: engine("container", "inspect", "--format",  # noqa: E731
                                "{{.HostConfig.RestartPolicy.Name}}", CONTAINER).stdout.strip()
        cemu("autostart", NAME)
        on = policy()
        cemu("autostart", NAME, "--off")
        return check("autostart", (on, policy()) == ("unless-stopped", "no"), f"{on}, then {policy()}")
    sys.path.insert(0, ROOT + "/lib")
    from cemu_cli.autostart import unit_text
    unit = f"{os.environ['XDG_RUNTIME_DIR']}/systemd/user/{CONTAINER}.service"
    systemctl = lambda *a: subprocess.run(["systemctl", "--user", *a], capture_output=True, text=True)  # noqa: E731
    state = lambda: engine("container", "inspect", "--format", "{{.State.Status}}", CONTAINER).stdout.strip()  # noqa: E731
    os.makedirs(os.path.dirname(unit), exist_ok=True)
    with open(unit, "w") as handle:
        text = unit_text(CONTAINER, "/usr/bin/podman")
        store = os.environ.get("CONTAINERS_STORAGE_CONF")      # a throwaway store for tests
        if store:
            text = text.replace("[Service]", f"[Service]\nEnvironment=CONTAINERS_STORAGE_CONF={store}")
        handle.write(text)
    try:
        cemu("stop", NAME)
        systemctl("daemon-reload")
        started = systemctl("start", CONTAINER)
        on = state()
        systemctl("stop", CONTAINER)
        check("autostart unit starts and stops the machine", (on, state()) == ("running", "exited"),
              f"{on}, then {state()} {started.stderr}")
    finally:
        os.unlink(unit)
        systemctl("daemon-reload")


began = time.monotonic()
clean()
with tempfile.TemporaryDirectory(prefix="cemu-test-cli-") as folder:
    with open(folder + "/made-outside", "w") as handle:
        handle.write("outside\n")
    try:
        {"inside": inside, "life": life}[options.part](folder)
    finally:
        clean()
print(f"{options.part}, {options.engine}, {options.image}: {failures} failed")
sys.exit(bool(failures))
