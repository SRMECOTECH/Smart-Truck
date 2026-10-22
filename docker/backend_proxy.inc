# Shared proxy settings for /api locations (included from nginx.conf).
# Path is preserved (no trailing slash), so /api/v1/... reaches the backend unchanged.
proxy_pass         http://backend:8090;
proxy_http_version 1.1;
proxy_set_header   Host              $host;
proxy_set_header   X-Real-IP         $remote_addr;
proxy_set_header   X-Forwarded-For   $proxy_add_x_forwarded_for;
proxy_set_header   X-Forwarded-Proto $scheme;
proxy_read_timeout 300s;
proxy_send_timeout 300s;
