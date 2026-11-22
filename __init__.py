"""Passive native entry point; no token reads, HTTP, task creation or installs."""
def register(ctx):
    from .hermes_max.plugin import register as register_max
    register_max(ctx)
