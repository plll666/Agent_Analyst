"""Use OS trust roots for the LLM client without replacing process-wide SSL classes."""

import os
import ssl


def client_context() -> ssl.SSLContext:
    """Build a scoped context compatible with boto3 and explicit container CA bundles."""
    try:
        import truststore
    except ImportError:
        return ssl.create_default_context()
    context = truststore.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    if bundle := os.environ.get("SSL_CERT_FILE"):
        context.load_verify_locations(cafile=bundle)
    return context
