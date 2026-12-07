from swe_sandbox.spec import resolve_spec


def test_pre_split_catalog_key():
    # Computed with the original TaskPilot distribution for this recipe.
    spec = {
        "source_image_ref": "example/test@sha256:" + "1" * 64,
        "base_commit": "2" * 40,
        "prepare_steps": ["true"],
        "session_start": ["true"],
        "post_patch_steps": ["true"],
    }
    assert resolve_spec(spec)["key"] == "fb09fcd7fb5e64ef0a378cc10911cfa1c67867ec745a39c6679f222e15d25a5a"
