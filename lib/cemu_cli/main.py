"""The commands."""
import argparse
import getpass
import glob
import io
import json
import os
import signal
import sys
import tarfile

from . import (DEFAULT_DISTRO, LABEL, LOCAL_IMAGE, REGISTRY, VERSION, CemuError, autostart,
               completion, doctor, gpucheck)
from . import plan as planning
from .browser import is_firefox, open_browser
from .engine import PORT_HINT, engine_error, pick
from .gpu import Host
from .machine import every, find, none_yet, say
from .plan import KEY_PATH, Plan

CHECKOUT = os.path.realpath(os.path.join(os.path.dirname(__file__), "..", ".."))

OVERVIEW = """\
cemu: Linux desktop machines in a browser tab, with this computer's GPU.

  cemu create                  make a machine and open its desktop
  cemu create work --distro ubuntu --share ~/Projects
  cemu open work               open it again

Machines
  create     make a machine and start it
  list       show all machines
  status     show one machine
  open       open its desktop in the browser
  start, stop, restart
  remove     delete a machine; its home folder stays unless you say so
  autostart  start it with the computer

Inside a machine
  enter      a shell
  run        run a command in this terminal:  cemu run work -- make test
  launch     start a program on the desktop:  cemu launch work -- firefox
  logs       what the machine wrote

More
  gpu        this computer's GPUs, and what a machine really uses
  doctor     find what is missing on this computer
  compose    print a machine as a compose file
  completion print shell completion for bash, zsh or fish

NAME may be left out when there is one machine (not for remove).
See `cemu COMMAND --help` for the options.
"""


class Parser(argparse.ArgumentParser):
    def error(self, message):
        raise CemuError(message, f"see: {self.prog} --help", 2)


def out_json(value):
    print(json.dumps(value, indent=2, ensure_ascii=False))


# -- create ------------------------------------------------------------------------

def distros():
    """Distributions this checkout can build; none outside a checkout."""
    files = glob.glob(os.path.join(CHECKOUT, "images", "Containerfile.*"))
    return sorted(os.path.basename(f).removeprefix("Containerfile.") for f in files)


def build_image(engine, distro):
    """Build a distribution's image from this checkout; returns its name."""
    ref = f"{LOCAL_IMAGE}:{distro}"
    say(f"Building {ref}; the first time takes a while...")
    # Podman's own format has no room for the image's health check.
    options = ["--format", "docker"] if engine.name == "podman" else []
    folder = os.path.join(CHECKOUT, "images")
    # What the build writes is progress, so it must not mix with --json.
    if engine.show("build", *options, "--tag", ref, "--file",
                   os.path.join(folder, "Containerfile." + distro), folder, stdout=sys.stderr):
        raise CemuError(f"building {ref} failed", "the reason is above")
    return ref


def get_image(engine, args):
    """Make sure the image is there; returns its name."""
    if args.image:
        ref = planning.check_image(args.image)
    else:
        distro = planning.check_word(args.distro or DEFAULT_DISTRO, "distribution")
        ref = f"{LOCAL_IMAGE}:{distro}"
        if args.build:
            if distro not in distros():
                have = ", ".join(distros())
                raise CemuError(f"there is no images/Containerfile.{distro} here",
                                f"you can build: {have}" if have
                                else "--build works from a checkout of cemu's repository", 2)
            return build_image(engine, distro)
        if engine.image_exists(ref):
            say(f"Using the image built here, {ref}")
            return ref
        ref = f"{REGISTRY}:{distro}"
    if args.pull or not engine.image_exists(ref):
        if ref.startswith("localhost/"):
            raise CemuError(f"{engine.name} has no image {ref}", "build it with: cemu create --build")
        say(f"Getting {ref}...")
        done = engine.run("pull", "--quiet", ref, check=False)
        if done.returncode:
            error = engine_error(engine.name, done.stderr)
            if not args.image and distro in distros():
                say(f"{error.message}\nThe image cannot be downloaded, so it is built here instead.")
                return build_image(engine, distro)
            raise CemuError(error.message, error.hint or "from a checkout you can use --build")
    return ref


def read_key(path):
    """A Tailscale key from a file or a prompt, never an argument; None for a link."""
    if path:
        try:
            with open(os.path.expanduser(path), encoding="ascii") as handle:
                key = handle.read(4096).strip()
        except (OSError, UnicodeDecodeError) as error:
            raise CemuError(f"cannot read the key in {path}: {getattr(error, 'strerror', 'not text')}",
                            "give a file that holds only the key", 2) from None
    elif sys.stdin.isatty():
        key = getpass.getpass("Tailscale auth key (not shown; Enter to log in with a link): ").strip()
        if not key:
            return None
    else:
        return None
    if not key or any(c.isspace() for c in key):
        raise CemuError("that is not a Tailscale key",
                        "make one at https://login.tailscale.com/admin/settings/keys", 2)
    return key


def key_archive(key):
    """The key as a tar for `cp -`, so that it never touches the host's disk."""
    data = (key + "\n").encode()
    folder, path = KEY_PATH.removeprefix("/etc/").split("/")
    target = io.BytesIO()
    with tarfile.open(fileobj=target, mode="w") as archive:
        entry = tarfile.TarInfo(folder)
        entry.type, entry.mode = tarfile.DIRTYPE, 0o755
        archive.addfile(entry)
        entry = tarfile.TarInfo(f"{folder}/{path}")
        entry.size, entry.mode = len(data), 0o600
        archive.addfile(entry, io.BytesIO(data))
    return target.getvalue()


def make_plan(args, engine, image, name, machines, host, key=None):
    listen = planning.check_listen(args.listen)
    env = {"RESOLUTION": planning.check_resolution(args.resolution),
           "AUDIO": "off" if args.no_audio else "on",
           "NETWORK": "tailscale" if args.tailscale else "direct",
           "GPU": args.gpu if args.gpu in ("auto", "off") else "on"}
    if engine.name == "docker":
        # No user namespace here, so the machine's user takes this user's ids.
        env["CEMU_UID"] = str(os.getuid() or 1000)
        env["CEMU_GID"] = str(os.getgid() or 1000)
    if args.desktop:
        env["DESKTOP"] = planning.check_word(args.desktop, "desktop name")
    port = None
    if args.tailscale:
        env["TS_HOSTNAME"] = planning.container_name(name)
        if key:
            env["TS_AUTHKEY_FILE"] = KEY_PATH
    else:
        taken = {m.plan.port: m.name for m in machines if m.plan.port}
        port = planning.pick_port(listen, args.port, taken)
    share, read_only = planning.check_share(args.share, args.yes) if args.share else (None, False)
    gpu = host.arguments(args.gpu, engine.rootless_podman)
    for note in gpu.notes:
        say(note)
    selinux = host.selinux() and (bool(share) or (gpu.gpu and not host.selinux_allows_dri())
                                  or bool(gpu.gpu and gpu.gpu.uses_cdi))
    if selinux:
        say("SELinux: this machine runs without label separation, so that it can use the "
            + ("shared folder." if share else "GPU."))
    return Plan(name=name, image=image, engine=engine.name, rootless=engine.rootless_podman,
                distro=None if args.image else args.distro or DEFAULT_DISTRO, env=env,
                listen=listen, port=port, gpu=gpu.gpu.name if gpu.gpu else None,
                devices=gpu.devices, keep_groups=gpu.keep_groups, gids=gpu.gids,
                label_disable=bool(selinux), share=share, share_read_only=read_only,
                memory=planning.check_memory(args.memory) if args.memory else None,
                cpus=planning.check_cpus(args.cpus) if args.cpus else None)


def cmd_create(args):
    args.tailscale = args.tailscale or bool(args.tailscale_key_file)
    if args.image and (args.distro or args.build):
        raise CemuError("--image cannot go with --distro or --build", "choose one", 2)
    if args.tailscale and (args.port or args.listen != "127.0.0.1"):
        raise CemuError("--tailscale publishes no port here", "leave out --port and --listen", 2)
    name = planning.clean_name(args.name or args.distro or DEFAULT_DISTRO)
    # Everything the user typed is checked before the slow part.
    listen = planning.check_listen(args.listen)
    planning.check_resolution(args.resolution)
    if args.share:
        planning.check_share(args.share, args.yes)
    engine = pick(args.engine)
    machines = every()
    if any(m.name == name for m in machines):
        raise CemuError(f"there is already a machine '{name}'",
                        f"open it with: cemu open {name}, or give the new one another name")
    container = planning.container_name(name)
    if engine.container_exists(container):
        raise CemuError(f"{engine.name} has a container {container} that is not cemu's",
                        "give the machine another name")
    volume = container + "-home"
    labels = engine.volume_labels(volume)
    if labels is not None and labels.get(LABEL) != "home":
        raise CemuError(f"{engine.name} has a volume {volume} that is not cemu's",
                        "give the machine another name")
    if planning.is_local(listen) and not args.tailscale:
        engine.check_loopback()
    if not planning.is_local(listen):
        say(f"Warning: {listen} lets other computers reach this desktop over plain HTTP, "
            "protected only by a short access code. Use it only on a network you trust. "
            "Safer: --tailscale, or an SSH tunnel (see docs/networking.md).")
    key = read_key(args.tailscale_key_file) if args.tailscale else None
    Host().choose(args.gpu)
    image = get_image(engine, args)
    plan = make_plan(args, engine, image, name, machines, Host(), key)
    if labels is None:
        engine.run("volume", "create", "--label", f"{LABEL}=home", volume)
    else:
        say(f"Using the home folder kept from an earlier '{name}' ({volume})")
    if engine.rootless_podman:
        say("Preparing the image; the first time takes a while...")
    try:
        start_new(engine, plan, key, retry=args.port is None and plan.port is not None)
    except CemuError:
        # Leave nothing behind that this command has just made.
        if labels is None:
            engine.run("volume", "rm", volume, check=False)
        raise
    say(f"Starting '{name}' with {engine.name}"
        + (f" and {plan.gpu}" if plan.gpu else ", drawing in software") + "...")
    machine = find(name, engine.name)
    report = machine.wait(args.timeout)
    for problem in report.get("errors") or []:
        say(f"Note: {problem}")
    if args.json:
        return out_json(details(machine, report))
    show_address(machine, args.open)


def start_new(engine, plan, key, retry):
    """Create and start the container, or leave none behind.

    Another program, or another `cemu create`, may take the port between
    choosing it and starting; a port that cemu chose itself is then replaced.
    """
    for attempt in range(5):
        created = None
        try:
            created = engine.run(*plan.create_args()).stdout.split()[-1]
            if key:
                engine.run("cp", "-", f"{created}:/etc", input=key_archive(key))
            engine.run("start", created, timeout=120)
            return
        except CemuError as error:
            if created:
                engine.run("rm", "--force", created, check=False)
            if not (retry and created and error.hint == PORT_HINT and attempt < 4):
                raise
            plan.port = planning.pick_port(plan.listen, None, {plan.port: "another"})


def show_address(machine, browser):
    url = machine.address()
    print(url)
    if browser is None:
        browser = sys.stdout.isatty()
    plan = machine.plan
    if browser and plan.port and machine.engine.rootless_podman and planning.is_local(plan.listen) \
            and is_firefox():
        say("Note: Firefox cannot show a machine that rootless Podman publishes on this computer "
            "only. Open the address in Chrome or another Chromium-based browser, or make the "
            "machine with --engine docker.")
    if browser and not open_browser(url):
        say("Open this address in a browser.")


# -- looking -----------------------------------------------------------------------

def cmd_open(args):
    machine = find(args.name, args.engine)
    machine.ensure_started()
    show_address(machine, False if args.print else True)


def cmd_list(args):
    machines = every(args.engine)
    if args.names:
        for machine in machines:
            print(machine.name)
        return
    if args.json:
        return out_json([m.summary() for m in machines])
    if not machines:
        problem = none_yet()
        return say(f"{problem.message[0].upper()}{problem.message[1:]}; {problem.hint}")
    rows = [("NAME", "STATE", "IMAGE", "GPU", "ADDRESS", "ENGINE")]
    for machine in machines:
        info = machine.summary()
        rows.append((info["name"], info["state"], info["distro"] or info["image"],
                     "yes" if info["gpu"] else "no",
                     info["address"] or info["network"], info["engine"]))
    table(rows)


def table(rows):
    widths = [max(len(str(row[i])) for row in rows) for i in range(len(rows[0]))]
    for row in rows:
        print("  ".join(str(cell).ljust(width) for cell, width in zip(row, widths)).rstrip())


def details(machine, report=None):
    """All there is to know, with the access code: the caller owns the machine."""
    info = machine.summary()
    report = report or machine.report()
    info["ready"] = bool(report and report.get("ready"))
    info["url"] = None
    if info["ready"]:
        try:
            info["url"] = machine.address()
        except CemuError:
            pass
    info["autostart"] = autostart.is_on(machine)
    # Its own address is left out: that has the port inside the container.
    info["inside"] = {k: v for k, v in report.items() if k != "url"} if report else None
    return info


def cmd_status(args):
    machine = find(args.name, args.engine)
    info = details(machine)
    if args.json:
        return out_json(info)
    inside = info["inside"] or {}
    gpu = inside.get("gpu") if isinstance(inside.get("gpu"), dict) else {}
    state = info["state"] + ("" if not machine.running else
                             ", ready" if info["ready"] else ", not ready yet")
    lines = [("Machine", info["name"]), ("State", state),
             ("Address", info["url"] or info["address"] or "none yet"),
             ("Engine", f"{info['engine']}, container {info['container']}"),
             ("Image", info["image"]), ("Desktop", inside.get("desktop")),
             ("GPU", gpu.get("name") or info["gpu"] or "none, drawing in software"),
             ("Encoder", gpu.get("encoder")), ("Audio", inside.get("audio")),
             ("Home", f"volume {info['home_volume']}"),
             ("Shared", info["share"] and info["share"]
              + (" (read only)" if machine.plan.share_read_only else "") + " as /shared"),
             ("Autostart", "on" if info["autostart"] else "off")]
    lines += [("Problem", problem) for problem in inside.get("errors") or []]
    for label, value in lines:
        if value not in (None, ""):
            print(f"{label + ':':<11}{value}")


def cmd_logs(args):
    machine = find(args.name, args.engine)
    options = (["--follow"] if args.follow else []) + (["--tail", str(args.tail)] if args.tail else [])
    return machine.engine.show("logs", *options, machine.id)


# -- start, stop, remove -----------------------------------------------------------

def cmd_start(args):
    machine = find(args.name, args.engine)
    if machine.running:
        say(f"'{machine.name}' is already running")
        machine.wait()
    else:
        machine.ensure_started()
    print(machine.address())


def cmd_stop(args):
    machine = find(args.name, args.engine)
    if not machine.running:
        return say(f"'{machine.name}' is not running")
    machine.engine.run("stop", machine.id, timeout=120)
    say(f"Stopped '{machine.name}'")


def cmd_restart(args):
    machine = find(args.name, args.engine)
    machine.engine.run("restart", machine.id, timeout=180)
    machine.state = "running"
    machine.wait()
    print(machine.address())


def cmd_remove(args):
    machine = find(args.name, args.engine, certain=True)
    # The volume that is really mounted there, whatever the labels say.
    engine, volume = machine.engine, machine.home_volume
    has_volume = bool(volume) and (engine.volume_labels(volume) or {}).get(LABEL) == "home"
    say(f"This removes, from {engine.name}:")
    say(f"  the machine {machine.name} (container {machine.container}, {machine.state}), "
        "with everything installed in it")
    if autostart.is_on(machine):
        say("  its autostart entry")
    if has_volume and args.volumes:
        say(f"  its home folder (volume {volume}), with ALL FILES in it")
    elif has_volume:
        say(f"It keeps the home folder (volume {volume}); add --volumes to delete that too.")
    if machine.plan.share:
        say(f"The shared folder {machine.plan.share} is not touched.")
    if not args.yes:
        if not sys.stdin.isatty():
            raise CemuError("nothing was removed: there is no terminal to ask on",
                            "add --yes to agree", 2)
        if input("Remove? [y/N] ").strip().lower() not in ("y", "yes"):
            say("Nothing was removed.")
            return 1
    autostart.turn_off(machine)
    # Podman can remove a container's volumes by itself with --volumes; that is not used.
    engine.run("rm", "--force", machine.id, timeout=120)
    if has_volume and args.volumes:
        engine.run("volume", "rm", volume)
    say(f"Removed '{machine.name}'")


# -- inside ------------------------------------------------------------------------

def cmd_enter(args):
    machine = find(args.name, args.engine)
    machine.ensure_started()
    terminal = sys.stdin.isatty() and sys.stdout.isatty()
    return machine.engine.show(*machine.user_exec_args(None, terminal))


def need_command(args):
    if not args.command:
        raise CemuError("there is no command to run",
                        f"write it after two hyphens: cemu {args.action} NAME -- COMMAND", 2)


def cmd_run(args):
    need_command(args)
    machine = find(args.name, args.engine)
    machine.ensure_started()
    terminal = sys.stdin.isatty() and sys.stdout.isatty()
    return machine.engine.show(*machine.user_exec_args(args.command, terminal))


def cmd_launch(args):
    need_command(args)
    machine = find(args.name, args.engine)
    machine.ensure_started()
    program = args.command[0]
    if machine.execute("cemu-run", "sh", "-c", 'command -v -- "$1"', "sh", program).returncode:
        raise CemuError(f"'{machine.name}' has no program '{program}'",
                        f"install it inside: cemu enter {machine.name}", 127)
    machine.engine.run("exec", "--detach", machine.id, "cemu-run", *args.command)
    say(f"Started {program} on the desktop of '{machine.name}'")


# -- the rest ----------------------------------------------------------------------

def cmd_gpu(args):
    host = Host()
    gpus = host.gpus()
    machine = None
    if args.name:
        machine = find(args.name, args.engine)
    else:
        running = [m for m in every(args.engine) if m.running]
        machine = running[0] if len(running) == 1 else None
    if machine and not machine.running:
        raise CemuError(f"'{machine.name}' is not running", f"start it with: cemu start {machine.name}")
    check = gpucheck.inspect_machine(machine) if machine else None
    if args.json:
        out_json({"host": [g.as_dict() for g in gpus], "machine": check})
        return 1 if check and check["given"] and not check["hardware"] else 0
    print("This computer")
    for gpu in gpus:
        problem = gpu.problem()
        print(f"  {gpu.name}")
        print(f"    {gpu.node or 'no render node'}, driver {gpu.driver or 'none'}, "
              + (f"PCI {gpu.pci}, " if gpu.pci else "")
              + ("can be shared" if not problem else f"cannot be shared: {problem[0]}"))
        if problem:
            print(f"    {problem[1]}")
    if not gpus:
        print("  no GPU found")
    if not check:
        if any(m.running for m in every(args.engine)):
            say("Add a machine's name to check what it uses.")
        return 0
    print(f"\nMachine '{machine.name}'")
    print(f"  given:    {', '.join(check['devices']) or 'no GPU'}")
    for device in check["vulkan"] or []:
        print(f"  Vulkan:   {device['name']}" + (f" ({device['driver']})" if device["driver"] else "")
              + ("" if device["hardware"] else ", software"))
    if check["encoders"] is not None:
        print(f"  encodes:  {', '.join(check['encoders']) or 'nothing'}")
    if check["reported"].get("encoder"):
        print(f"  streams:  {check['reported']['encoder']}")
    if check["hardware"]:
        print("  result:   works, the desktop user draws on the GPU")
        return 0
    print(f"  result:   software rendering; {check['problem']}")
    return 1 if check["given"] else 0


def cmd_compose(args):
    print(find(args.name, args.engine).plan.compose(), end="")


def cmd_autostart(args):
    machine = find(args.name, args.engine)
    if args.off:
        autostart.turn_off(machine)
        return say(f"'{machine.name}' no longer starts by itself")
    note = autostart.turn_on(machine)
    say(f"'{machine.name}' now starts with the computer" if not note
        else f"'{machine.name}' now starts by itself. {note}")


def cmd_doctor(args):
    found = doctor.examine()
    missing = [item for item in found if item["state"] == "missing"]
    if args.json:
        out_json(found)
        return 1 if missing else 0
    signs = {"ok": "ok     ", "note": "note   ", "missing": "MISSING"}
    for item in found:
        print(f"{signs[item['state']]}  {item['check']}: {item['detail']}")
        if item["fix"]:
            print(f"           {item['fix']}")
    print("\nReady." if not missing else "\nFix what is MISSING, then run this again.")
    return 1 if missing else 0


def cmd_completion(args):
    print(completion.script(args.shell, parser()), end="")


# -- options -----------------------------------------------------------------------

def parser():
    top = Parser(prog="cemu", add_help=False)
    top.add_argument("-h", "--help", action="store_true")
    top.add_argument("--version", action="store_true")
    commands = top.add_subparsers(dest="action", parser_class=Parser, metavar="COMMAND")

    def add(name, function, text, named=True, as_json=False, usage=None):
        sub = commands.add_parser(name, help=text, description=text[0].upper() + text[1:] + ".",
                                  usage=usage)
        sub.set_defaults(function=function)
        if named:
            sub.add_argument("name", metavar="NAME", **({"nargs": "?"} if named != "needed" else {}))
        sub.add_argument("--engine", choices=("podman", "docker"), help="use this engine only")
        if as_json:
            sub.add_argument("--json", action="store_true", help="print JSON")
        return sub

    sub = add("create", cmd_create, "make a machine and start it", as_json=True,
              usage="cemu create [NAME] [options]")
    sub.add_argument("--distro", help=f"distribution, such as arch or ubuntu (default: {DEFAULT_DISTRO})")
    sub.add_argument("--image", metavar="REF", help="use this image instead")
    sub.add_argument("--build", action="store_true", help="build the image from this checkout")
    sub.add_argument("--pull", action="store_true", help="get the newest image first")
    sub.add_argument("--gpu", default="auto", metavar="GPU",
                     help="auto, on, off, amd, intel, nvidia, or a node such as renderD129")
    sub.add_argument("--memory", metavar="SIZE", help="limit, such as 8g")
    sub.add_argument("--cpus", metavar="N", help="limit, such as 4")
    sub.add_argument("--resolution", default="1920x1080", metavar="WxH", help="default: 1920x1080")
    sub.add_argument("--desktop", metavar="NAME", help="which of the image's desktops to start")
    sub.add_argument("--share", metavar="DIR[:ro]", help="show this folder as /shared")
    sub.add_argument("--port", type=int, metavar="N", help="port here (default: a free one)")
    sub.add_argument("--listen", default="127.0.0.1", metavar="ADDRESS",
                     help="address to listen on (default: this computer only)")
    sub.add_argument("--tailscale", action="store_true",
                     help="put it on your tailnet instead; with a key or a login link")
    sub.add_argument("--tailscale-key-file", metavar="FILE", help="read that key from a file")
    sub.add_argument("--no-audio", action="store_true", help="no sound")
    sub.add_argument("--open", action=argparse.BooleanOptionalAction, default=None,
                     help="open the browser (default: when run in a terminal)")
    sub.add_argument("--timeout", type=int, default=180, metavar="SECONDS",
                     help="how long to wait for the desktop (default: 180)")
    sub.add_argument("--yes", action="store_true", help="allow --share of a risky folder")

    sub = add("open", cmd_open, "open a machine's desktop in the browser")
    sub.add_argument("--print", action="store_true", help="only print the address")
    sub = add("list", cmd_list, "show all machines", named=False, as_json=True)
    sub.add_argument("--names", action="store_true", help="print only names")
    add("status", cmd_status, "show one machine", as_json=True)
    add("start", cmd_start, "start a machine")
    add("stop", cmd_stop, "stop a machine")
    add("restart", cmd_restart, "restart a machine")
    add("enter", cmd_enter, "open a shell in a machine, as its desktop user")
    add("run", cmd_run, "run a command in a machine, in this terminal",
        usage="cemu run [NAME] -- COMMAND...")
    add("launch", cmd_launch, "start a graphical program on a machine's desktop",
        usage="cemu launch [NAME] -- COMMAND...")
    sub = add("logs", cmd_logs, "show what a machine wrote")
    sub.add_argument("-f", "--follow", action="store_true", help="keep showing new lines")
    sub.add_argument("--tail", type=int, metavar="N", help="only the last N lines")
    add("gpu", cmd_gpu, "show this computer's GPUs, and check what a machine uses", as_json=True)
    sub = add("remove", cmd_remove, "delete a machine, but keep its home folder", named="needed")
    sub.add_argument("--volumes", action="store_true", help="delete its home folder too")
    sub.add_argument("--yes", "-y", action="store_true", help="do not ask")
    add("compose", cmd_compose, "print a machine as a compose file")
    sub = add("autostart", cmd_autostart, "start a machine with the computer")
    sub.add_argument("--off", action="store_true", help="stop doing that")
    sub = commands.add_parser("doctor", help="find what is missing on this computer",
                              description="Find what is missing on this computer.")
    sub.add_argument("--json", action="store_true", help="print JSON")
    sub.set_defaults(function=cmd_doctor)
    sub = commands.add_parser("completion", help="print shell completion",
                              description="Print shell completion.")
    sub.add_argument("shell", choices=("bash", "zsh", "fish"))
    sub.set_defaults(function=cmd_completion)
    return top


def parse(argv):
    command = []
    if argv and argv[0] in ("run", "launch") and "--" in argv:
        at = argv.index("--")
        argv, command = argv[:at], argv[at + 1:]
    elif argv and argv[0] in ("run", "launch") and len(argv) > 2 and not argv[1].startswith("-"):
        raise CemuError("put two hyphens before the command",
                        f"cemu {argv[0]} {argv[1]} -- {' '.join(argv[2:])}", 2)
    args = parser().parse_args(argv)
    args.command = command
    return args


def main(argv=None):
    signal.signal(signal.SIGPIPE, signal.SIG_DFL)
    try:
        args = parse(sys.argv[1:] if argv is None else argv)
        if args.version:
            print(f"cemu {VERSION}")
            return 0
        if args.help or not args.action:
            print(OVERVIEW, end="")
            return 0
        return args.function(args) or 0
    except CemuError as error:
        say(f"cemu: {error.message}" + (f"\n      {error.hint}" if error.hint else ""))
        return error.code
    except KeyboardInterrupt:
        say("\ncemu: interrupted. See what there is with: cemu list")
        return 130
    except EOFError:
        say("\ncemu: nothing was done")
        return 1
