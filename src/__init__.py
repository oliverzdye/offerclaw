"""Keep browser and AI dependencies out of the settings-only workers."""
from importlib import import_module

_MODULES = {
    "Database": "database",
    "Browser": "browser",
    "BrowserActionExecutor": "browser_actions",
    "JobFilter": "job_filter",
    "JobApplier": "job_applier",
    "ApplyAIAssistant": "ai_assistant",
}
__all__ = list(_MODULES)


def __getattr__(name):
    if name not in _MODULES:
        raise AttributeError(name)
    obj = getattr(import_module(f".{_MODULES[name]}", __name__), name)
    globals()[name] = obj
    return obj
