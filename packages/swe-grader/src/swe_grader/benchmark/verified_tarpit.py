"""Reserve a real unrouted TCP timeout target for the Requests-2317 suite."""

import os


CASE = "psf__requests-2317"
NAME = "frognano-verified-2317-tarpit-20261123-v2"
LABEL = "frognano.verified-tarpit"
SUBNET = "10.255.255.0/28"
ADDRESS = "10.255.255.1"


def inspect_tarpit(client):
    name = os.environ.get("SWE_VERIFIED_TARPIT_NETWORK", NAME)
    network = client.networks.get(name)
    attrs = network.attrs
    configs = (attrs.get("IPAM") or {}).get("Config") or []
    options = attrs.get("Options") or {}
    if (attrs.get("Driver") != "bridge" or attrs.get("Internal") is not True
            or (attrs.get("Labels") or {}).get(LABEL) != NAME
            or attrs.get("EnableIPv6") or len(configs) != 1
            or configs[0].get("Subnet") != SUBNET
            or (configs[0].get("AuxiliaryAddresses") or {}).get("tarpit") != ADDRESS
            or options.get("com.docker.network.bridge.gateway_mode_ipv4") != "isolated"
            or options.get("com.docker.network.bridge.enable_icc") != "false"):
        raise ValueError("Verified Requests-2317 tarpit must be the labeled isolated bridge")
    return network.id
