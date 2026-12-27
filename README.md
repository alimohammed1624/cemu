<h1 align="center">cemu</h1>

<p align="center">A Linux desktop in a browser tab, with your real GPU and no virtual machine.</p>

<p align="center">
  <a href="https://github.com/alimohammed1624/cemu/actions/workflows/checks.yml"><img alt="Checks" src="https://github.com/alimohammed1624/cemu/actions/workflows/checks.yml/badge.svg"></a>
  <a href="https://github.com/alimohammed1624/cemu/actions/workflows/images.yml"><img alt="Images" src="https://github.com/alimohammed1624/cemu/actions/workflows/images.yml/badge.svg"></a>
  <a href="LICENSE"><img alt="License: MIT" src="https://img.shields.io/badge/license-MIT-green"></a>
</p>

<p align="center">
  <img src="docs/assets/desktop.png" width="800" alt="The cemu desktop, seen in a browser">
</p>

Projects like [qemus/qemu](https://github.com/qemus/qemu) put a virtual machine in
a container and show it in your browser. cemu leaves the virtual machine out:

- **The machine is an ordinary container** in rootless Podman or Docker. It uses only
  the memory its programs use.
- **Your GPU works in it directly**, as in Podman's toolbox: Vulkan, OpenGL and
  compute, without passthrough. Your own desktop keeps using it too.
- **[TailRemote](https://github.com/LewisOrton/tailremote) shows the desktop** instead of
  VNC: video encoded by the GPU, with sound.

> [!NOTE]
> This is not Cemu, the Wii U emulator. If you have that installed, the installer
> tells you and offers another name.

## Try it

You need Linux, Python 3.10, and Podman or Docker 28. Older versions of Docker can show
the desktop to other computers in your network, even when told not to.

```sh
curl -fsSL https://raw.githubusercontent.com/alimohammed1624/cemu/main/install.sh | sh
cemu create           # makes a machine and opens its desktop
```

The first line puts cemu into `~/.local`, without sudo. Run it again to update, or with
`| sh -s -- --uninstall` to remove it.

**Open it in Chrome, Chromium, Edge or a similar browser.** Firefox [can't show
machines](docs/networking.md#udp-or-tcp) made with rootless Podman, only those made with
`--engine docker`.

`cemu doctor` tells you what is missing. The image is a download of 500 to
700 MB. If it can't be downloaded, cemu builds it on your computer.

## Use it

```sh
cemu create work --distro ubuntu --share ~/Projects   # ~/Projects appears as /shared
cemu open work                                        # the desktop, in your browser
cemu enter work                                       # a shell
cemu run work -- make test                            # a command, in this terminal
cemu launch work -- firefox                           # a program, on its desktop
cemu gpu work                                         # what the machine's GPU really does
cemu remove work                                      # keeps its home folder; --volumes deletes it
```

`cemu --help` lists the rest, such as limits for memory and processors, starting
with the computer, and printing a machine as a compose file.

Your user in the machine has `sudo`, and the package manager works as usual.
Programs you install stay until you remove the machine. `/home` is a volume and
outlives it.

## Or with a compose file

[compose.yaml](compose.yaml) is all you need, without the `cemu` command. Change it as you like:

```sh
curl -fsSLO https://raw.githubusercontent.com/alimohammed1624/cemu/main/compose.yaml
docker compose up -d
docker compose exec machine cemu-url    # the address to open
```

It also works with `podman-compose`.

## The GPU

| GPU | How | State |
| --- | --- | --- |
| AMD | `/dev/dri`, and `/dev/kfd` for ROCm | Tested on a Radeon 8060S: Vulkan, OpenGL and video encoding. ROCm is untested |
| Intel | `/dev/dri` | Untested |
| NVIDIA | [CDI](https://github.com/cncf-tags/container-device-interface) | Untested |
| None | Software rendering and encoding | Tested |

## Open it from another device

By default only your own computer can connect. [How the picture reaches your
browser](docs/networking.md) explains the choices:

- **SSH:** `ssh -L 7443:127.0.0.1:7443 you@pc`, then open the same address.
- **Tailscale:** `cemu create --tailscale` makes the machine a member of your tailnet.
  A complete login is untested.
- **Your own network:** `--listen`. The page is then plain HTTP with a six-character
  access code, so only on a network you trust.

## Is it safe?

A container shares your computer's kernel, so it separates programs less strictly
than a virtual machine does. Don't use cemu for software you believe is hostile.
cemu never uses `--privileged`, and rootless Podman gives the machine no more
rights than your own user has. If you want a machine with its own kernel, use
[Artemis](https://github.com/alimohammed1624/artemis), which shares the GPU with a
QEMU virtual machine.

## Develop

In a clone, `./install.sh` links that clone instead of downloading a copy.

| Path | What it is |
| --- | --- |
| `cemu`, `lib` | The command, in Python without dependencies |
| `images` | The container images, and the relay that fits a session through one port, in Go |
| `tests/cli` | `python3 -m unittest discover -s tests/cli` |
| `tests/image/test.sh` | Uses an image from a real browser. Needs Chromium, Node.js and jq |
| [docs/design.md](docs/design.md) | Decisions, and what the command and the images expect of each other |

cemu is written from scratch and contains no code from other
desktop-in-a-container projects. Please keep it so.

## License

[MIT](LICENSE). The images also contain [software with its own
licences](docs/third-party.md), among them TailRemote (AGPL-3.0).
