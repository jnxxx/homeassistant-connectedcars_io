"""Support for connectedcars.io / Min Volkswagen integration."""

DOMAIN = "connectedcars_io"
CONF_HEALTH_SENSITIVITY = "health_sensitivity"
CONF_REGION = "region"

# Connected Cars runs separate regional instances. The value is the domain
# suffix used for both auth-api.<suffix> and api.<suffix>.
REGIONS = {
    "global": "connectedcars.io",
    "eu1": "eu1.connectedcars.io",
    "au1": "au1.connectedcars.io",
    "sp1": "sp1.connectedcars.io",
}
DEFAULT_REGION = "global"

# Namespaces without an organisation prefix are the Danish Semler apps.
DEFAULT_NAMESPACE_PREFIX = "semler"


def full_namespace(namespace: str) -> str:
    """Return the x-organization-namespace header value for a namespace.

    "minvolkswagen" -> "semler:minvolkswagen" (backwards compatible),
    "vwaustralia:app" -> "vwaustralia:app" (already fully qualified).
    """
    namespace = namespace.strip()
    if ":" in namespace:
        return namespace
    return f"{DEFAULT_NAMESPACE_PREFIX}:{namespace}"
