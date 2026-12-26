#!/usr/bin/env python3
"""A stand-in for podman and docker: keeps its state in a JSON file, logs each call."""
import json
import os
import sys
import time

NAME = os.path.basename(sys.argv[0])
FOLDER = os.environ["FAKE_STATE"]
FILE = os.path.join(FOLDER, NAME + ".json")
args = sys.argv[1:]

with open(os.path.join(FOLDER, "calls.jsonl"), "a") as log:
    log.write(json.dumps([NAME, *args]) + "\n")
try:
    with open(FILE) as handle:
        state = json.load(handle)
except FileNotFoundError:
    state = {"containers": {}, "volumes": {}, "images": []}


def save():
    with open(FILE, "w") as handle:
        json.dump(state, handle)


def fail(text, code=125):
    sys.stderr.write(text + "\n")
    sys.exit(code)


def container(key):
    for name, data in state["containers"].items():
        if key in (name, data["Id"]):
            return name, data
    fail(f"Error: no such container {key}")


def options(names):
    """Values of repeated options, as {option: [values]}."""
    found = {}
    for at, arg in enumerate(args):
        if arg in names:
            found.setdefault(arg, []).append(args[at + 1])
    return found


def labels(pairs):
    return dict(p.split("=", 1) for p in pairs)


if NAME == os.environ.get("FAKE_SLOW") and args[0] == "ps":
    time.sleep(3)
broken = os.environ.get("FAKE_BROKEN", "").split(",")
if NAME in broken:
    fail("Cannot connect to the Docker daemon at unix:///var/run/docker.sock.", 1)
action = args[0]
if action in os.environ.get("FAKE_FAIL", "").split(","):
    fail(os.environ.get("FAKE_MESSAGE", "Error: address already in use"))
if action in ("info", "version"):
    print(os.environ.get("FAKE_VERSION", "{}"))
elif action == "--version":
    print(NAME, "version 1")
elif action == "ps":
    wanted = args[args.index("--filter") + 1].removeprefix("label=").split("=", 1)
    for data in state["containers"].values():
        if os.environ.get("FAKE_BAD_FILTER") or data["Config"]["Labels"].get(wanted[0]) == wanted[1]:
            print(data["Id"])
elif args[:2] == ["container", "inspect"]:
    if "--format" in args:
        name, data = container(args[-1])
        print(data["State"]["Status"] if "Status" in args[3] else data["Id"])
    else:
        print(json.dumps([container(key)[1] for key in args[2:]]))
elif args[:2] == ["image", "inspect"]:
    if args[-1] not in state["images"]:
        fail("Error: no such image")
elif action == "pull":
    state["images"].append(args[-1])
    save()
elif action == "build":
    state["images"].append(args[args.index("--tag") + 1])
    save()
elif args[:2] == ["volume", "inspect"]:
    if args[2] not in state["volumes"]:
        fail("Error: no such volume")
    print(json.dumps([{"Name": args[2], "Labels": state["volumes"][args[2]]}]))
elif args[:2] == ["volume", "create"]:
    state["volumes"][args[-1]] = labels(options(["--label"]).get("--label", []))
    save()
elif args[:2] == ["volume", "rm"]:
    del state["volumes"][args[2]]
    save()
elif action == "create":
    given = options(["--name", "--label", "--env", "--mount"])
    mounts = [dict(p.partition("=")[::2] for p in m.split(",")) for m in given.get("--mount", [])]
    name = given["--name"][0]
    ident = f"{NAME}{len(state['containers']):060d}"
    state["containers"][name] = {
        "Id": ident, "Name": ("/" if NAME == "docker" else "") + name, "Created": "2026-01-01",
        "State": {"Status": "created", "ExitCode": 0},
        "Mounts": [{"Type": m["type"], "Name": m["source"], "Destination": m["target"]}
                   for m in mounts if m["type"] == "volume"],
        "HostConfig": {"RestartPolicy": {"Name": "no"}},
        "Config": {"Labels": labels(given["--label"]), "Env": given.get("--env", []),
                   "Image": args[-1]}}
    save()
    print(ident)
elif action == "cp":
    with open(os.path.join(FOLDER, "cp.tar"), "wb") as handle:
        handle.write(sys.stdin.buffer.read())
elif action in ("start", "restart", "stop"):
    if action == "start" and os.environ.get("FAKE_START_FAILS_ONCE") and not state.get("failed"):
        state["failed"] = True
        save()
        fail("Error: pasta failed with exit code 1:\nCouldn't listen on requested ports")
    container(args[-1])[1]["State"]["Status"] = "exited" if action == "stop" else "running"
    save()
elif action == "update":
    container(args[-1])[1]["HostConfig"]["RestartPolicy"]["Name"] = args[2]
    save()
elif action == "rm":
    del state["containers"][container(args[-1])[0]]
    save()
elif action == "logs":
    print("Error: the display server failed")
elif action == "exec":
    name, data = next((n, d) for n, d in state["containers"].items() if d["Id"] in args)
    command = args[args.index(data["Id"]) + 1:]
    if command[0] == "cemu-run":
        command = command[1:]
        if command[0] == "env":
            command = [c for c in command[1:] if "=" not in c[:12]]
    if command[0] == "cemu-status":
        if os.environ.get("FAKE_DIES"):
            data["State"]["Status"] = "exited"
            save()
            sys.exit(1)
        state["asked"] = state.get("asked", 0) + 1
        save()
        if os.environ.get("FAKE_LINK") and state["asked"] < 4:
            print(json.dumps({"ready": False, "errors": ["open this: " + os.environ["FAKE_LINK"]]}))
            sys.exit(1)
        print(json.dumps({"ready": True, "url": "http://127.0.0.1:7443/", "desktop": "labwc",
                          "gpu": {"vendor": "amd", "name": "Fake", "render_node": "/dev/dri/renderD128"},
                          "audio": "on", "network": "direct", "errors": []}))
    elif command[0] == "cemu-url":
        print("http://127.0.0.1:7443/#code=SECRET")
    elif command[0] == "getent":
        print("cemu:x:1000:1000::/home/cemu:/usr/bin/fish")
    elif command[0] == "vulkaninfo":
        print("GPU0:\n\tdeviceType = PHYSICAL_DEVICE_TYPE_"
              + ("CPU" if os.environ.get("FAKE_SOFTWARE") else "INTEGRATED_GPU")
              + "\n\tdeviceName = Fake GPU\n\tdriverName = radv")
    elif command[0] == "sh":
        sys.exit(0 if command[-1] != "missing" else 1)
    elif command[0] == "exit":
        sys.exit(int(command[1]))
else:
    fail(f"Error: the fake engine does not know {args}")
