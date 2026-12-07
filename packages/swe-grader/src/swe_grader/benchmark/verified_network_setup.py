"""Attach loopback-only benchmark services before the official test command."""

from pathlib import Path
import shlex

from .verified_environment import START, TEST_SETUP_FAILED
from .verified_network_fixture import REQUESTS_CASES, fixture_hosts


def configure_network_fixture(instance, script):
    hosts = fixture_hosts(instance)
    if not hosts:
        return script
    payload = Path(__file__).with_name("verified_network_fixture.py").read_text()
    failure = "printf '%s\\n' {} >&2; exit 86".format(shlex.quote(TEST_SETUP_FAILED))
    before = '''fixture_dir=$(mktemp -d /tmp/verified-fixture.XXXXXX) || { FAILURE; }
fixture_ca_target=
fixture_cleanup() {
    if [ -n "$fixture_ca_target" ] && [ -f "$fixture_dir/client-ca.orig" ]; then
        cat "$fixture_dir/client-ca.orig" > "$fixture_ca_target"
    fi
    if [ -n "$fixture_pid" ]; then
        kill "$fixture_pid" 2>/dev/null || :
        wait "$fixture_pid" 2>/dev/null || :
    fi
    if [ -f "$fixture_dir/service.log" ]; then
        cat "$fixture_dir/service.log"
    fi
    rm -rf -- "$fixture_dir"
}
trap fixture_cleanup EXIT
cat > "$fixture_dir/service.py" <<'VERIFIED_LOOPBACK_FIXTURE_PY'
PAYLOAD
VERIFIED_LOOPBACK_FIXTURE_PY
/opt/miniconda3/bin/python "$fixture_dir/service.py" "$fixture_dir" HOSTS > "$fixture_dir/service.log" 2>&1 &
fixture_pid=$!
for attempt in $(seq 1 100); do
    [ -f "$fixture_dir/ready" ] && break
    kill -0 "$fixture_pid" 2>/dev/null || break
    sleep 0.05
done
[ -f "$fixture_dir/ready" ] || { FAILURE; }
unset http_proxy https_proxy all_proxy HTTP_PROXY HTTPS_PROXY ALL_PROXY
fixture_ca_target=$(python -c 'import requests.certs; print(requests.certs.where())') || { FAILURE; }
[ -s "$fixture_ca_target" ] || { FAILURE; }
cp -- "$fixture_ca_target" "$fixture_dir/client-ca.orig" || { FAILURE; }
cat "$fixture_dir/ca.pem" >> "$fixture_ca_target" || { FAILURE; }
export REQUESTS_CA_BUNDLE="$fixture_ca_target"
export CURL_CA_BUNDLE="$fixture_ca_target"
export SSL_CERT_FILE="$fixture_ca_target"
'''.replace("FAILURE", failure).replace("HOSTS", shlex.join(hosts)).replace("PAYLOAD", payload.rstrip("\n"))
    if instance in REQUESTS_CASES:
        before += "export HTTPBIN_URL=http://httpbin.org/\n"
    if script.count(START) != 1:
        raise ValueError("Expected one Verified start marker for the loopback fixture")
    return script.replace(START, before + START, 1)
