"""PRISM Studio: audit claims against the records that are supposed to support them."""

from importlib.metadata import PackageNotFoundError, version

try:
    __version__ = version("prism-studio")
except PackageNotFoundError:  # running from a source tree that was never installed
    __version__ = "0.0.0+source"
