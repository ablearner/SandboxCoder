import pytest


def test_config_rejects_unbounded_settings(tmp_path):
    from sandboxcoder.config import Settings

    with pytest.raises(ValueError):
        Settings(data_dir=tmp_path, task_timeout=0)


def test_installation_identity_is_stable_and_secret_repr_hidden(tmp_path):
    from sandboxcoder.config import Settings

    a = Settings(data_dir=tmp_path, api_key="secret-credential")
    b = Settings(data_dir=tmp_path)
    assert a.owner == b.owner
    assert a.db_path == tmp_path / "state.sqlite"
    assert "secret-credential" not in repr(a)
