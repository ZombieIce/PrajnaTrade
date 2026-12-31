import pytest


@pytest.fixture(autouse=True)
def isolated_rebuild_owner(request, monkeypatch, tmp_path_factory):
    if request.path.name.startswith("test_rebuild_"):
        monkeypatch.setenv("PRAJNA_DATA_DIR", str(tmp_path_factory.mktemp("owner")))
