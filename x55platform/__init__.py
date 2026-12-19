"""X55 Platform v1 offline reference prototype."""

from .config import ConfigError, ConfigStore, ResolvedConfig
from .input_core import InputCore
from .viewport import Viewport

__all__ = ["ConfigError", "ConfigStore", "ResolvedConfig", "InputCore", "Viewport"]
__version__ = "1.0.0-offline.1"
