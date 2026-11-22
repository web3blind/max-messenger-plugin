"""Explicit per-client trust; never mutates process or system TLS defaults."""
import ssl


def api_ssl_context(ca_file=None):
    context = ssl.create_default_context()
    if ca_file is not None:
        context.load_verify_locations(cafile=str(ca_file))
    context.minimum_version = ssl.TLSVersion.TLSv1_2
    return context


def media_ssl_context():
    return api_ssl_context()
