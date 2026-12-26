from importlib.metadata import PackageNotFoundError
from importlib.metadata import version as _version

try:
    __version__ = _version("charmos")
except PackageNotFoundError:
    __version__ = "dev"
