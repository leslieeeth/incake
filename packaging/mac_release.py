"""Prepare the Apple Silicon runtime and assemble the desktop application."""
import argparse
import asyncio
import base64
import csv
from hashlib import sha256
import json
from pathlib import Path
import shutil
import sys
import tempfile

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
OMISSIONS = "2e5b9985c155dadb0d6361f7d04f532331145e03d48f5fdc6c8ea4724ecd26b0"
SUPPLEMENTS = ("THIRD_PARTY_EXPANDED.txt", "PYTHON-BUILD-NOTICES.txt",
               "NATIVE-NOTICES.txt", "SOURCE-LOCATIONS.txt")


def select_mac_site(site, output):
    """Create a filtered copy, verifying the eight non-Mac files before omission."""
    if site.is_symlink() or not site.is_dir() or output.resolve().is_relative_to(site.resolve()):
        raise ValueError("expected separate staging directories")
    if any(p.is_symlink() or not (p.is_dir() or p.is_file()) for p in site.rglob("*")):
        raise ValueError("unexpected site entry")
    record = Path("pywebview-6.2.1.dist-info/RECORD")
    rows = list(csv.reader((site / record).read_text().splitlines()))
    omit = [r for r in rows if r[0].startswith("webview/lib/")]
    index = "".join(sorted(",".join(row) + "\n" for row in omit))
    if sha256(index.encode()).hexdigest() != OMISSIONS:
        raise ValueError("review non-Mac webview inventory")
    for name, digest, size in omit:
        data = (site / name).read_bytes()
        expected = base64.urlsafe_b64encode(sha256(data).digest()).rstrip(b"=").decode()
        if digest != "sha256=" + expected or str(len(data)) != size:
            raise ValueError("unexpected webview binary")
    shutil.copytree(site, output)
    for name, _, _ in omit:
        (output / name).unlink()
    with (output / record).open("w", newline="") as stream:
        csv.writer(stream).writerows(row for row in rows if row not in omit)


def check_runtime(runtime):
    from importlib.metadata import distributions
    import re
    site = runtime / "lib/python3.12/site-packages"
    pins = (HERE / "runtime.txt").read_text().splitlines() + ["china-bean-importers==0.0.7"]
    actual = sorted(re.sub("[-_.]+", "-", d.name.lower()) + "==" + d.version
                    for d in distributions(path=[str(site)]))
    if sorted(pins) != actual or any((site / p).exists() for p in ("lxml", "bs4", "soupsieve")):
        raise ValueError("unexpected distribution dependencies")
    vendored = HERE.parent / "vendor/china_bean_importers/china_bean_importers"
    def sources(folder):
        return {p.relative_to(folder): sha256(p.read_bytes()).digest() for p in folder.rglob("*.py")}
    if not vendored.is_dir() or sources(vendored) != sources(site / "china_bean_importers"):
        raise ValueError("vendor wheel differs from application source")
    return site


def build(runtime, output, version, *, release=False, assembler=None, mcp_sdk=None):
    import build_macos
    import third_party_notices
    root = HERE.parent
    site = check_runtime(runtime)
    notices, bom, review = third_party_notices.inventory(root, site, runtime)
    print(f"{len(bom['components'])} components, {len(review['findings'])} review items")
    manifest = json.loads((HERE / "mac-source-sha256.json").read_bytes())
    if "THIRD_PARTY_NOTICES.txt" in manifest and (
            sha256(notices).hexdigest() != manifest["THIRD_PARTY_NOTICES.txt"]
            or third_party_notices.read(root, "THIRD_PARTY_NOTICES.txt") != notices):
        raise ValueError("rebuild notices for changed dependencies")
    archive_name = f"incake-{version}-mcp-macos-arm64.zip"
    make_icon = build_macos.build_icon

    def resources(dest):
        # Distributions may reuse the exact icon from the verified beta 3 runtime.
        icon = runtime.parent / "incake.icns"
        if (not icon.is_symlink() and icon.is_file()
                and sha256(icon.read_bytes()).hexdigest() ==
                "302577e7e2e2f231d20f4c4150a67a541afb9fafe0318a3fa55cf0d721922674"
                and sha256((HERE / "ledger-mac-icon.svg").read_bytes()).hexdigest() ==
                "4efb8aeb89856366310b1964d84fd9ce350adb89bd470eae08f98162f0edfe25"):
            shutil.copyfile(icon, dest / "incake.icns")
        else:
            make_icon(dest)
        folder = dest / "ThirdParty"
        folder.mkdir()
        for path, target in [
            ("LICENSE", dest / "LICENSE"), ("NOTICE.md", dest / "NOTICE.md"),
            ("BRANDING.md", dest / "BRANDING.md"),
            ("incake_connectors/LICENSE", folder / "CONNECTORS-MIT.txt"),
            ("packaging/csv_wasm/NOTICES.txt", folder / "CSV-WASM.txt"),
            *((f"packaging/notice_sources/{name}", folder / name) for name in SUPPLEMENTS),
        ]:
            source = root / path
            if source.is_symlink() or sha256(source.read_bytes()).hexdigest() != manifest[path]:
                raise ValueError("changed distribution notice")
            shutil.copyfile(source, target)
        (folder / "THIRD_PARTY_NOTICES.txt").write_bytes(notices)

        if mcp_sdk is not None:
            import build_local_mcp
            installer = HERE / "install_local_mcp.py"
            if installer.is_symlink() or sha256(installer.read_bytes()).hexdigest() != manifest["packaging/install_local_mcp.py"]:
                raise ValueError("changed MCP installer")
            shutil.copyfile(installer, dest / "mcp_launcher.py")
            build_local_mcp.build(dest / archive_name, mcp_sdk, version)

    build_macos.build_icon = resources
    try:
        folder = "incake" if release else "incake Development"
        identifier = "io.github.leslieeeth.incake" if release else "local.incake.development"
        (assembler or build_macos.build)(output, None, Path("~/Library/Application Support") / folder,
                          version, identifier, runtime_dir=runtime)
    finally:
        build_macos.build_icon = make_icon
    if mcp_sdk is not None:
        # Exercise the actual embedded archive without installing to the builder's home.
        sys.path.insert(0, str(root / "tools"))
        import check_desktop_release as pair
        archive = output / "Contents/Resources" / archive_name
        with tempfile.TemporaryDirectory() as tmp:
            sdk = pair.unpack_pair(archive, version, Path(tmp)) / "sdk"
            if not release:
                pair.check_native_extensions(sdk)
                print(json.dumps(asyncio.run(pair.verify(output, sdk)), sort_keys=True))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    actions = parser.add_subparsers(required=True)
    stage = actions.add_parser("stage")
    for name in ("site", "output"):
        stage.add_argument(name, type=Path)
    stage.set_defaults(action=select_mac_site)
    app = actions.add_parser("build")
    for name in ("runtime", "output"):
        app.add_argument(name, type=Path)
    app.add_argument("version")
    app.add_argument("--release", action="store_true", help="Use the public app identity and data location")
    app.add_argument("--mcp-sdk", type=Path, help="Bundle the offline MCP installer before signing")
    app.set_defaults(action=build)
    options = vars(parser.parse_args())
    options.pop("action")(**options)
