#!/bin/sh
# Runs from /docker-entrypoint.d before nginx starts. Turns ADMIN_ALLOW_CIDRS
# ("203.0.113.10/32,10.0.0.0/8") into the geo include nginx.conf reads.
# Empty => only the VM itself is admin (see nginx.conf).
set -eu
out=/etc/nginx/admin_allow.geo
: > "$out"
for cidr in $(echo "${ADMIN_ALLOW_CIDRS:-}" | tr ',' ' '); do
    case "$cidr" in
        *[!0-9./:a-fA-F]*) echo "nginx-admin-allow: skipping invalid entry '$cidr'" >&2 ;;
        *) echo "$cidr 1;" >> "$out" ;;
    esac
done
echo "nginx-admin-allow: $(wc -l < "$out") admin range(s)"
