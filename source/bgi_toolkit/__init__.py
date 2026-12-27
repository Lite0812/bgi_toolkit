"""Unified BGI script toolkit."""

__version__ = "1.3.0"

from .gdb_tool import GdbFormatError, decode_gdb, encode_gdb

__all__ = ["GdbFormatError", "decode_gdb", "encode_gdb", "__version__"]
