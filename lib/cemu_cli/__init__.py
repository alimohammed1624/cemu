"""The cemu command line. Standard library only."""

VERSION = "0.1.0"
LABEL = "io.github.alimohammed1624.cemu"
REGISTRY = "ghcr.io/alimohammed1624/cemu"
LOCAL_IMAGE = "localhost/cemu"
DEFAULT_DISTRO = "arch"


class CemuError(Exception):
    """A problem to show as one line, with the next step."""

    def __init__(self, message, hint=None, code=1):
        super().__init__(message)
        self.message = message
        self.hint = hint
        self.code = code
