import httpx
import pytest

from sandboxcoder.client import ProductClient


def test_import_filters_credentials_and_export_never_overwrites(tmp_path):
    source = tmp_path / "source"
    source.mkdir()
    (source / "app.py").write_text("print(1)")
    (source / ".env").write_text("SECRET=do-not-send")
    seen = []

    def handler(request):
        seen.append(request)
        if request.method == "POST":
            assert b"do-not-send" not in request.content
            return httpx.Response(201, json={"id": "project", "name": "source"})
        return httpx.Response(200, json={"files": {"app.py": "print(1)"}})

    with ProductClient(transport=httpx.MockTransport(handler)) as client:
        project, skipped = client.import_project(source)
        assert project["id"] == "project"
        assert ".env" in skipped
        target = tmp_path / "export"
        client.export_project("project", target)
        assert (target / "app.py").read_text() == "print(1)"
        with pytest.raises(FileExistsError):
            client.export_project("project", target)
