"""Secure Hermes: mask locally, reason globally.

A gateway that sits between Hermes Agent and every model call it makes. Sensitive spans are
replaced with typed session tokens before anything leaves the trust boundary, and the
originals are restored by code from an encrypted session vault.
"""

__version__ = "1.0.0"
