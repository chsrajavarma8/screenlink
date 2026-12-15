"""Input injection, window management, macros, clipboard and file helpers."""
from .commands import CommandError, validate
from .input_base import InputBackend, NullInput, create_input_backend
from .safety import SafetyState
from .windows_base import NullWindowManager, WindowInfo, WindowManager, create_window_manager

__all__ = [
           "CommandError",
           "InputBackend",
           "NullInput",
           "NullWindowManager",
           "SafetyState",
           "WindowInfo",
           "WindowManager",
           "create_input_backend",
           "create_window_manager",
           "validate",
]
