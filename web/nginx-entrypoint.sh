#!/bin/sh
set -eu

# Railway assigns an environment-scoped DNS resolver inside each container.
# Nginx needs this resolver at request time when proxy_pass uses a hostname
# variable, otherwise it can pin a private service IP until the next restart.
BACKEND_DNS_RESOLVER="$(awk '$1 == "nameserver" { print $2; exit }' /etc/resolv.conf)"
if [ -z "$BACKEND_DNS_RESOLVER" ]; then
  echo "No DNS nameserver found in /etc/resolv.conf; cannot configure dynamic backend proxying." >&2
  exit 1
fi

case "$BACKEND_DNS_RESOLVER" in
  *:*) BACKEND_DNS_RESOLVER="[$BACKEND_DNS_RESOLVER]" ;;
esac
export BACKEND_DNS_RESOLVER

exec /docker-entrypoint.sh "$@"
