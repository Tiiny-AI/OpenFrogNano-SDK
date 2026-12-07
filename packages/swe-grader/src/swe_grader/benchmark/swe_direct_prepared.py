"""Run-local adapter: create only frozen image IDs, without inspect/build/pull."""
import re


def direct_builder(harness, allowed):
    allowed = frozenset(allowed)
    if not allowed or any(not re.fullmatch(r"sha256:[0-9a-f]{64}", i) for i in allowed):
        raise ValueError("Prepared execution requires immutable image IDs")

    def build(test_spec, client, run_id, logger, nocache, force_rebuild=False):
        if force_rebuild or test_spec.instance_image_key not in allowed:
            raise ValueError("Prepared image identity/rebuild mismatch")
        try:
            return client.containers.create(
                image=test_spec.instance_image_key,
                name=test_spec.get_instance_container_name(run_id),
                user=harness.DOCKER_USER, detach=True, command="tail -f /dev/null",
                platform=test_spec.platform,
                cap_add=test_spec.docker_specs.get("run_args", {}).get("cap_add", []))
        except Exception as exc:
            raise harness.BuildImageError(test_spec.instance_id, str(exc), logger) from exc
    return build
