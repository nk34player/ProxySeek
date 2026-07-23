"""proxyseek: unofficial Python client + local HTTP chat server for chat.deepseek.com.

Public surface re-exported here on purpose (matches the old flat `dsk.api`
import habit users already have) so `from proxyseek import DeepSeekAPI`
works without knowing the internal client/pow/cloudflare/server package split.
"""

from proxyseek.client.api import DeepSeekAPI
from proxyseek.exceptions import (
    APIError,
    AuthenticationError,
    CloudflareError,
    DeepSeekError,
    NetworkError,
    RateLimitError,
)

__version__ = "1.1.0"

__all__ = [
    "DeepSeekAPI",
    "DeepSeekError",
    "AuthenticationError",
    "RateLimitError",
    "NetworkError",
    "CloudflareError",
    "APIError",
    "__version__",
]
