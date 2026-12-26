"""No network or native login required for release selection tests."""
import json
import subprocess
from zipfile import ZipFile

import pytest

from tools import macos_release_gate as gate


def release(version):
    name = f"incake-{version}-macos-arm64.zip"
    return dict(tag_name="v"+version, draft=False, assets=[dict(
        name=name, state="uploaded", digest="sha256:"+"a"*64,
        browser_download_url=f"{gate.RELEASES}/download/v{version}/{name}")])


def test_catalog_orders_patches_and_accepts_stable():
    rows = [release("1.0.0-beta.10"), release("1.0.0-beta.2"), {"draft":True}]
    assert list(gate.history("1.0.0", lambda _:rows)) == ["1.0.0-beta.2", "1.0.0-beta.10"]
    with pytest.raises(RuntimeError):
        gate.history("1.0.0-beta.9", lambda _:rows)


@pytest.mark.parametrize("field", ["name", "state", "digest", "browser_download_url"])
def test_missing_or_redirected_asset_is_not_skipped(field):
    r = release("1.0.0")
    r["assets"][0][field] = "unexpected"
    with pytest.raises(RuntimeError):
        gate.history("1.1.0", lambda _: [r])


def test_missing_or_duplicate_history_aborts():
    r = release("1.0.0")
    for rows in ([], [r, r], [dict(r, tag_name="malformed")]):
        with pytest.raises(RuntimeError):
            gate.history("2.0.0", lambda _: rows)


def test_catalog_credentials_are_scoped_to_the_release_api(monkeypatch):
    import io
    import os

    calls = []

    class TestAPI:
        def open(self, request, timeout):
            assert "INCAKE_RELEASES_TOKEN" not in os.environ
            assert request.full_url == gate.API + "&page=1"
            assert request.get_header("Authorization") == "Bearer fixture"
            assert "Authorization" not in request.headers
            calls.append(request.full_url)
            return io.BytesIO(json.dumps([release("1.0.0")]).encode())

    monkeypatch.setenv("INCAKE_RELEASES_TOKEN", "fixture")
    monkeypatch.setattr(gate, "build_opener", lambda policy: TestAPI())
    assert list(gate.history("1.0.1")) == ["1.0.0"]
    assert len(calls) == 1
    assert gate._catalog_reader() is gate.fetch


@pytest.mark.parametrize("mode", ["headless", "native", "failed-image", "missing-mcp", "different-mcp"])
def test_release_image_uses_checked_zip_bundle(tmp_path, monkeypatch, mode):
    import check_desktop_release as paired
    import check_macos_native as native

    version = "1.0.1"
    package = tmp_path / "incake-1.0.1-macos-arm64.zip"
    package.write_bytes(b"app")
    companion = paired.pair_path(package, version)
    companion.write_bytes(b"mcp")
    catalog = {"1.0.0": {}}
    (tmp_path / "history.json").write_text(json.dumps(catalog))
    monkeypatch.setattr(gate, "history", lambda v: catalog)
    monkeypatch.setattr(gate.upgrade, "verify_app", lambda app, v: None)
    monkeypatch.setattr(gate, "unpack", lambda path, dest, v: dest / "incake.app")
    monkeypatch.setattr(paired, "check_pair", lambda app, v, path: {"sha256": gate.digest(path)})
    monkeypatch.setattr(gate, "matrix", lambda apps: None)
    monkeypatch.setattr(gate.upgrade, "exercise", lambda old, new: None)
    checked = []
    monkeypatch.setattr(native, "verify", lambda builds, app: checked.append(app))
    dmg = package.with_suffix(".dmg")

    def build(command, *, check):
        assert check and checked == [tmp_path / "candidate/incake.app"]
        assert command[2:] == [checked[0], dmg, tmp_path]
        if mode == "failed-image":
            raise subprocess.CalledProcessError(1, command)
        dmg.write_bytes(b"image")

    monkeypatch.setattr(gate.subprocess, "run", build)
    receipt = tmp_path / "verified.json"
    embedded = tmp_path / "candidate/incake.app/Contents/Resources" / companion.name
    embedded.parent.mkdir(parents=True)
    if mode != "missing-mcp":
        embedded.write_bytes(b"other" if mode == "different-mcp" else companion.read_bytes())
    if mode in ("missing-mcp", "different-mcp"):
        with pytest.raises(RuntimeError, match="embedded MCP"):
            gate.check(version, tmp_path, package, True)
        assert not receipt.exists() and not checked
        return
    if mode == "failed-image":
        with pytest.raises(subprocess.CalledProcessError):
            gate.check(version, tmp_path, package, True)
        assert not receipt.exists()
        return
    gate.check(version, tmp_path, package, mode == "native")
    if mode == "headless":
        assert not receipt.exists() and not dmg.exists()
        assert "dmg" not in json.loads((tmp_path / "partial.json").read_text())
    else:
        assert json.loads(receipt.read_text())["dmg"] == {"name": dmg.name, "sha256": gate.digest(dmg)}


@pytest.fixture
def delivery(tmp_path):
    base = "incake-1.0.1"
    app = tmp_path / f"{base}-macos-arm64.zip"
    dmg = app.with_suffix(".dmg")
    mcp = tmp_path / f"{base}-mcp-macos-arm64.zip"
    for path in (app, dmg, mcp):
        path.write_text(path.name)
    commit = b"a" * 40
    (tmp_path / "SOURCE_COMMIT").write_bytes(commit + b"\n")
    with ZipFile(tmp_path / f"{base}-source.zip", "w") as archive:
        archive.comment = commit
        archive.writestr(f"{base}/README.md", "fixture")
    record = dict(version="1.0.1", native=True, sha256=gate.digest(app),
                  mcp=dict(sha256=gate.digest(mcp)), dmg=dict(name=dmg.name, sha256=gate.digest(dmg)))
    (tmp_path / "verified.json").write_text(json.dumps(record))
    return tmp_path


def test_release_checksums_cover_only_verified_delivery(delivery):
    expected = {p.name: gate.digest(p) for p in delivery.iterdir()}
    gate.checksum_assets("1.0.1", delivery)
    lines = (delivery / "SHA256SUMS").read_text().splitlines()
    assert sorted(lines) == sorted(f"{digest}  {name}" for name, digest in expected.items())


@pytest.mark.parametrize("case", ["old.dmg", "extra.zip", ".hidden", "missing", "directory", "symlink"])
def test_unexpected_delivery_stops_checksums(delivery, case):
    source = delivery / "incake-1.0.1-source.zip"
    if case in ("missing", "directory", "symlink"):
        source.unlink()
    else:
        (delivery / case).touch()
    if case == "directory":
        source.mkdir()
    elif case == "symlink":
        source.symlink_to("SOURCE_COMMIT")
    with pytest.raises(RuntimeError, match="inventory"):
        gate.checksum_assets("1.0.1", delivery)
    assert not (delivery / "SHA256SUMS").exists()


@pytest.mark.parametrize("case", ["version", "native", "name", "macos-arm64.zip", "mcp-macos-arm64.zip", "macos-arm64.dmg"])
def test_mismatched_receipt_stops_checksums(delivery, case):
    receipt = delivery / "verified.json"
    record = json.loads(receipt.read_bytes())
    if case == "name":
        record["dmg"]["name"] = "old.dmg"
    elif case in ("version", "native"):
        record[case] = "1.0.0" if case == "version" else False
    else:
        (delivery / f"incake-1.0.1-{case}").write_bytes(b"changed")
    receipt.write_text(json.dumps(record))
    with pytest.raises(RuntimeError, match="wrong release receipt|untested"):
        gate.checksum_assets("1.0.1", delivery)
    assert not (delivery / "SHA256SUMS").exists()


@pytest.mark.parametrize("commit,comment", [
    (b"b" * 40, b"a" * 40), (b"a" * 40, b""), (b"a" * 39, b"a" * 39),
    (b"g" * 40, b"g" * 40), (b"a" * 40 + b"\nextra", b"a" * 40), (b"a" * 40, None),
], ids=["mismatch", "no-comment", "short", "non-hex", "extra-line", "invalid-zip"])
def test_invalid_source_stops_checksums(delivery, commit, comment):
    (delivery / "SOURCE_COMMIT").write_bytes(commit)
    source = delivery / "incake-1.0.1-source.zip"
    if comment is None:
        source.write_bytes(b"not a ZIP")
    else:
        with ZipFile(source, "a") as archive:
            archive.comment = comment
    with pytest.raises(RuntimeError, match="source"):
        gate.checksum_assets("1.0.1", delivery)
    assert not (delivery / "SHA256SUMS").exists()
